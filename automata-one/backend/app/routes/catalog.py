#app/routes/catalog.py
import os, shutil
from decimal import Decimal, InvalidOperation
from math import ceil
from typing import List, Union
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.models.app_user import AppUser
from app.services import notification as notification_service
from app.services import template_lineage_impact

from app.db.session import get_db
from app.crud import catalog as crud
from app.crud import product as product_crud
from app.crud.catalog import (
    bulk_update_profile_prices,
    get_glass_types_page,
    get_other_materials_page,
    get_profiles_page,
    get_remotes_page,
    set_glass_type_active,
    set_other_material_active,
    set_profile_active,
    set_remote_active,
)
from app.crud.other_material_variant import get_variants_by_material, resolve_variant_price
from app.schemas.catalog import (
    CatalogCombinedOut,
    DealerCatalogCombinedOut,
    DealerCatalogProductListOut,
    DealerCatalogProductOut,
    CatalogProductListOut,
    CatalogProductOut,
    CatalogSystemListOut,
    CatalogSystemOut,
    GlassTypeCreate,
    GlassTypeOut,
    GlassTypePageOut,
    GlassTypeUpdate,
    OtherMaterialCreate,
    OtherMaterialOut,
    OtherMaterialPageOut,
    OtherMaterialVariantOut,
    ProfileBulkPricingUpdateIn,
    ProfileBulkPricingUpdateOut,
    ProfileCreate, ProfileUpdate, ProfileOut, ProfilePageOut,
    ProfileLengthsOut, ProfileLengthsIn, ProfileLengthVariantOut,
    RemoteCreate, RemoteOut, RemotePageOut
)
from app.schemas.product import ProductOut, ProductSettingsUpdate, PublishRequest
from app.schemas.system import (
    CatalogSubchildrenResponse,
    CatalogSystemsResponse,
    SubchildSummaryReadModel,
    TerminalCandidateResponse,
)
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.profile import Profile
from app.services.catalog_browse import CatalogBrowseContractError, CatalogBrowseService
from app.services.terminal_candidate import TerminalCandidateService
from app.services.cart_pricing import (
    mark_draft_projects_price_stale_for_catalog_item,
    mark_draft_projects_price_stale_for_profile_ids,
)
from app.services.lineage_resolution import LineageInvariantViolation
from app.services.other_materials import hydrate_other_material_mode

router = APIRouter(prefix="/api/catalog", tags=["Catalog"])
public_router = APIRouter(tags=["CatalogBrowse"])

PHASE00_APPROVED_CATALOG_ROUTE_TRACE = (
    {
        "block": "API signature",
        "contract_endpoint": "GET /catalog/systems",
        "module": "app.routes.catalog",
        "symbol": "list_systems",
        "phase": "phase01.01",
        "status": "contract-route",
    },
)
PHASE00_APPROVED_CATALOG_ENDPOINTS = tuple(
    entry["contract_endpoint"] for entry in PHASE00_APPROVED_CATALOG_ROUTE_TRACE
)


def _build_catalog_browse_error_response(exc: CatalogBrowseContractError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "error": {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
        },
    )


def _with_catalog_transition_headers(response: JSONResponse, *, link_target: str | None = None) -> JSONResponse:
    response.headers["Deprecation"] = "true"
    response.headers["Sunset"] = "migration-window"
    if link_target:
        response.headers["Link"] = f"<{link_target}>; rel=\"successor-version\""
    return response


PRICE_CHANGE_FIELDS: dict[str, tuple[str, ...]] = {
    "profile": ("press_price", "painted_price"),
    "glass": ("unit_price",),
    "other_material": ("unit_price",),
    "remote": ("price",),
}


def _normalize_number(value: object) -> Decimal | str | None:
    if value is None:
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return str(value)


def _to_display_value(value: object) -> str | None:
    if value is None:
        return None
    try:
        return format(Decimal(str(value)), "f")
    except (InvalidOperation, TypeError, ValueError):
        return str(value)


def _build_price_changes(
    *,
    old_values: dict[str, object],
    new_values: dict[str, object],
) -> dict[str, dict[str, str | None]]:
    out: dict[str, dict[str, str | None]] = {}
    for field in sorted(set(old_values.keys()) | set(new_values.keys())):
        old_value = old_values.get(field)
        new_value = new_values.get(field)
        if _normalize_number(old_value) == _normalize_number(new_value):
            continue
        out[field] = {
            "old": _to_display_value(old_value),
            "new": _to_display_value(new_value),
        }
    return out


def _emit_price_update_notifications(
    db: Session,
    *,
    performed_by: UUID,
    updated_items: list[dict],
) -> None:
    if not updated_items:
        return
    try:
        notification_service.send_price_update_notification(
            db,
            updated_items=updated_items,
            performed_by=performed_by,
        )
        db.commit()
    except Exception:
        db.rollback()


def _mark_catalog_price_staleness(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
) -> None:
    mark_draft_projects_price_stale_for_catalog_item(
        db,
        item_type=item_type,
        item_id=item_id,
        commit=True,
    )


def _product_error_to_http(exc: ValueError) -> HTTPException:
    detail = str(exc)
    lowered = detail.lower()
    if "not found" in lowered:
        return HTTPException(status_code=404, detail=detail)
    if "already exists" in lowered or "conflict" in lowered:
        return HTTPException(status_code=409, detail=detail)
    return HTTPException(status_code=400, detail=detail)


def _lineage_violation_to_http(exc: LineageInvariantViolation) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "error_code": "LINEAGE_INVARIANT_VIOLATION",
            "message": "Lineage constraint violated.",
            "details": {
                "reason_code": exc.reason_code,
                **dict(getattr(exc, "details", {}) or {}),
            },
            "retryable": False,
        },
    )


def _ensure_master_item_delete_allowed(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
) -> None:
    try:
        template_lineage_impact.ensure_master_item_delete_allowed(
            db,
            item_type=item_type,
            item_id=item_id,
        )
    except LineageInvariantViolation as exc:
        raise _lineage_violation_to_http(exc)


def _serialize_other_material_variants(material: OtherMaterial, db: Session) -> list[OtherMaterialVariantOut]:
    hydrated_material = hydrate_other_material_mode(material)
    variants = get_variants_by_material(db, hydrated_material.id, only_active=True)
    return [
        OtherMaterialVariantOut(
            id=row.id,
            material_id=row.material_id,
            length_mm=int(row.length_mm),
            label=row.label,
            unit_price_override=float(row.unit_price_override) if row.unit_price_override is not None else None,
            computed_price=float(resolve_variant_price(hydrated_material, row)),
            is_active=bool(row.is_active),
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
        for row in variants
    ]


def _serialize_other_material_out(material: OtherMaterial, db: Session) -> OtherMaterialOut:
    hydrated_material = hydrate_other_material_mode(material)
    payload = OtherMaterialOut.from_orm(hydrated_material)
    payload.variants = _serialize_other_material_variants(hydrated_material, db)
    return payload


@router.get("/systems", response_model=CatalogSystemListOut)
def list_catalog_systems(
    search: str | None = Query(default=None, min_length=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    items, total = crud.get_catalog_systems(
        db,
        is_admin=(current_user.role == "admin"),
        search=search,
        page=page,
        page_size=page_size,
    )
    return CatalogSystemListOut(
        items=[CatalogSystemOut(**item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@public_router.get("/catalog/systems", response_model=CatalogSystemsResponse)
def list_systems(
    cursor: str | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        return CatalogBrowseService(db).list_systems(
            cursor=cursor,
            search=search,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@public_router.get("/catalog/systems/{system_id}/subchildren", response_model=CatalogSubchildrenResponse)
def list_system_subchildren(
    system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        payload = CatalogBrowseService(db).list_system_subchildren(
            system_id=system_id,
            actor=current_user,
        )
        return _with_catalog_transition_headers(
            JSONResponse(status_code=200, content=jsonable_encoder(payload)),
            link_target=f"/api/systems/{system_id}/subchildren",
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@public_router.get("/catalog/subchildren/{subchild_id}/subchildren", response_model=CatalogSubchildrenResponse)
def list_subchild_children(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        payload = CatalogBrowseService(db).list_subchild_children(
            subchild_id=subchild_id,
            actor=current_user,
        )
        return _with_catalog_transition_headers(
            JSONResponse(status_code=200, content=jsonable_encoder(payload)),
            link_target=f"/api/subchildren/{subchild_id}/subchildren",
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@public_router.get("/api/systems/{system_id}/subchildren", response_model=list[SubchildSummaryReadModel])
def list_system_subchildren_summary_compat(
    system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        return CatalogBrowseService(db).list_system_subchildren_summary(
            system_id=system_id,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@public_router.get("/api/subchildren/{subchild_id}/subchildren", response_model=list[SubchildSummaryReadModel])
def list_subchild_children_summary_compat(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        return CatalogBrowseService(db).list_subchild_children_summary(
            subchild_id=subchild_id,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@public_router.get("/catalog/subchildren/{subchild_id}/terminal-candidate", response_model=TerminalCandidateResponse)
def get_terminal_candidate(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        payload = TerminalCandidateService(db).build_terminal_candidate(
            subchild_id=subchild_id,
            actor=current_user,
        )
        response = JSONResponse(status_code=200, content=jsonable_encoder(payload))
        return _with_catalog_transition_headers(
            response,
            link_target=f"/api/subchildren/{subchild_id}/sellable-surface",
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_browse_error_response(exc)


@router.get("/products", response_model=Union[DealerCatalogProductListOut, CatalogProductListOut])
def list_catalog_products(
    search: str | None = Query(default=None, min_length=1),
    category: str | None = Query(default=None, min_length=1),
    pricing_type: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = current_user.role == "admin"
    items, total = crud.get_catalog_products(
        db,
        is_admin=is_admin,
        search=search,
        category=category,
        pricing_type=pricing_type,
        page=page,
        page_size=page_size,
    )
    if is_admin:
        return CatalogProductListOut(
            items=[CatalogProductOut(**item) for item in items],
            total=total,
            page=page,
            page_size=page_size,
        )
    return DealerCatalogProductListOut(
        items=[DealerCatalogProductOut(**item) for item in items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/", response_model=Union[DealerCatalogCombinedOut, CatalogCombinedOut])
def list_catalog_combined(
    type: str = Query(default="all"),
    search: str | None = Query(default=None, min_length=1),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = current_user.role == "admin"
    try:
        payload = crud.get_catalog_combined(
            db,
            is_admin=is_admin,
            kind=type,
            search=search,
            page=page,
            page_size=page_size,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if is_admin:
        return CatalogCombinedOut(
            systems=[CatalogSystemOut(**item) for item in payload["systems"]],
            products=[CatalogProductOut(**item) for item in payload["products"]],
            total_systems=int(payload["total_systems"]),
            total_products=int(payload["total_products"]),
        )
    return DealerCatalogCombinedOut(
        systems=[CatalogSystemOut(**item) for item in payload["systems"]],
        products=[DealerCatalogProductOut(**item) for item in payload["products"]],
        total_systems=int(payload["total_systems"]),
        total_products=int(payload["total_products"]),
    )

# ----- PROFILE CRUD -----

@router.post("/profiles", response_model=ProfileOut, status_code=201, dependencies=[Depends(get_current_admin)])
def create_profile(payload: ProfileCreate, db: Session = Depends(get_db)):
    # Duplicate profil_kodu check
    if crud.get_profile_by_code(db, payload.profil_kodu):
        raise HTTPException(
            status_code=400,
            detail=f"Profile with kod '{payload.profil_kodu}' already exists"
        )
    try:
        return crud.create_profile(db, payload)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Failed to create profile due to database constraint"
        )

@router.get("/profiles", response_model=ProfilePageOut)
def list_profiles(
    q: str | None = Query(None, description="Profil kodu/ismine göre filtre (contains, case-insensitive)"),
    limit: int = Query(50, ge=1, le=200, description="Sayfa başına kayıt (page size)"),
    page: int = Query(1, ge=1, description="1'den başlayan sayfa numarası"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = (current_user.role == "admin")
    offset = (page - 1) * limit

    items, total = get_profiles_page(
        db=db,
        is_admin=is_admin,
        q=q,
        limit=limit,
        offset=offset,
    )

    total_pages = ceil(total / limit) if total > 0 else 0
    return ProfilePageOut(
        items=items,
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.put(
    "/profiles/bulk-pricing",
    response_model=ProfileBulkPricingUpdateOut,
    dependencies=[Depends(get_current_admin)],
)
def bulk_update_profiles_pricing(
    payload: ProfileBulkPricingUpdateIn,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    try:
        result = bulk_update_profile_prices(db, payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))

    if int(result.get("updated_count") or 0) > 0:
        _emit_price_update_notifications(
            db,
            performed_by=current_admin.id,
            updated_items=[
                {
                    "item_type": "profile_bulk",
                    "item_name": "Toplu Profil Fiyatı",
                    "changes": {
                        "operation": payload.operation,
                        "targets": ",".join(payload.targets or []),
                        "updated_count": str(result.get("updated_count", 0)),
                    },
                }
            ],
        )
        updated_profile_ids = list(result.get("updated_profile_ids") or [])
        if updated_profile_ids:
            mark_draft_projects_price_stale_for_profile_ids(
                db,
                profile_ids=updated_profile_ids,
                commit=True,
            )

    return ProfileBulkPricingUpdateOut(**result)


@router.get("/profiles/{profile_id}", response_model=ProfileOut)
def get_profile(
    profile_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_profile(db, profile_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    # Bayi: silinmiş veya pasif profil göremez
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Profile not found")
    return obj


@router.get("/profiles/{profile_id}/lengths", response_model=ProfileLengthsOut)
def get_profile_lengths(
    profile_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_profile(db, profile_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Profile not found")
    return ProfileLengthsOut(profile_id=profile_id, lengths_mm=crud.get_profile_lengths_mm(db, profile_id))


@router.get("/profiles/{profile_id}/variants", response_model=List[ProfileLengthVariantOut])
def list_profile_length_variants(
    profile_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_profile(db, profile_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Profile not found")
    return [ProfileLengthVariantOut(**item) for item in crud.get_profile_length_variants(db, profile_id)]


@router.put(
    "/profiles/{profile_id}/lengths",
    response_model=ProfileLengthsOut,
    dependencies=[Depends(get_current_admin)],
)
def put_profile_lengths(
    profile_id: UUID,
    payload: ProfileLengthsIn,
    db: Session = Depends(get_db),
):
    obj = crud.get_profile(db, profile_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    if obj.is_deleted:
        raise HTTPException(status_code=404, detail="Profile not found")
    try:
        lengths = crud.replace_profile_lengths_mm(db, profile_id, payload.lengths_mm)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return ProfileLengthsOut(profile_id=profile_id, lengths_mm=lengths)

@router.put("/profiles/{profile_id}", response_model=ProfileOut, dependencies=[Depends(get_current_admin)])
def update_profile(
    profile_id: UUID,
    payload: ProfileUpdate,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    existing = crud.get_profile(db, profile_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Profile not found")
    old_values = {field: getattr(existing, field, None) for field in PRICE_CHANGE_FIELDS["profile"]}

    try:
        obj = crud.update_profile(db, profile_id, payload, commit=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")

    new_values = {field: getattr(obj, field, None) for field in PRICE_CHANGE_FIELDS["profile"]}
    changes = _build_price_changes(old_values=old_values, new_values=new_values)
    if changes:
        _emit_price_update_notifications(
            db,
            performed_by=current_admin.id,
            updated_items=[
                {
                    "item_type": "profile",
                    "item_id": str(obj.id),
                    "item_name": obj.profil_kodu or obj.profil_isim,
                    "changes": changes,
                }
            ],
        )
        _mark_catalog_price_staleness(db, item_type="profile", item_id=obj.id)

    db.refresh(obj)
    return obj

@router.delete("/profiles/{profile_id}", status_code=204, dependencies=[Depends(get_current_admin)])
def delete_profile(profile_id: UUID, db: Session = Depends(get_db)):
    _ensure_master_item_delete_allowed(db, item_type="profile", item_id=profile_id)
    crud.delete_profile(db, profile_id)
    return

# ----- PROFILE IMAGE HANDLING -----
IMAGE_DIR = "profile_images"
if not os.path.exists(IMAGE_DIR):
    os.makedirs(IMAGE_DIR, exist_ok=True)

@router.post("/profiles/{profile_id}/image", status_code=201, dependencies=[Depends(get_current_admin)])
def upload_profile_image(profile_id: UUID, file: UploadFile = File(...), db: Session = Depends(get_db)):
    obj = crud.get_profile(db, profile_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    ext = os.path.splitext(file.filename)[1]
    filename = f"{obj.profil_kodu}{ext}"
    filepath = os.path.join(IMAGE_DIR, filename)
    with open(filepath, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    obj.profil_kesit_fotograf = filepath
    db.commit()
    db.refresh(obj)
    return {"filename": filename}

@router.get("/profiles/{profile_id}/image")
def get_profile_image(
    profile_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_profile(db, profile_id)
    if not obj or not obj.profil_kesit_fotograf:
        raise HTTPException(status_code=404, detail="Image not found")
    # Bayi: silinmiş/pasif profilin görselini göremez
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Image not found")
    return FileResponse(obj.profil_kesit_fotograf)

@router.put("/profiles/{profile_id}/image", dependencies=[Depends(get_current_admin)])
def update_profile_image(profile_id: UUID, file: UploadFile = File(...), db: Session = Depends(get_db)):
    obj = crud.get_profile(db, profile_id)
    if not obj or not obj.profil_kesit_fotograf:
        raise HTTPException(status_code=404, detail="Profile or image not found")
    old_path = obj.profil_kesit_fotograf
    if os.path.exists(old_path):
        os.remove(old_path)
    ext = os.path.splitext(file.filename)[1]
    filename = f"{obj.profil_kodu}{ext}"
    filepath = os.path.join(IMAGE_DIR, filename)
    with open(filepath, "wb") as buffer:
        shutil.copyfileobj(file.file, buffer)
    obj.profil_kesit_fotograf = filepath
    db.commit()
    db.refresh(obj)
    return {"filename": filename}

@router.delete("/profiles/{profile_id}/image", status_code=204, dependencies=[Depends(get_current_admin)])
def delete_profile_image(profile_id: UUID, db: Session = Depends(get_db)):
    obj = crud.get_profile(db, profile_id)
    if not obj or not obj.profil_kesit_fotograf:
        raise HTTPException(status_code=404, detail="Profile or image not found")
    path = obj.profil_kesit_fotograf
    if os.path.exists(path):
        os.remove(path)
    obj.profil_kesit_fotograf = None
    db.commit()
    return

# ----- PROFILE ACTIVATE/DEACTIVATE -----

@router.put("/profiles/{profile_id}/activate", response_model=ProfileOut, dependencies=[Depends(get_current_admin)])
def activate_profile(profile_id: UUID, db: Session = Depends(get_db)):
    obj = set_profile_active(db, profile_id, True)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    return obj

@router.put("/profiles/{profile_id}/deactivate", response_model=ProfileOut, dependencies=[Depends(get_current_admin)])
def deactivate_profile(profile_id: UUID, db: Session = Depends(get_db)):
    obj = set_profile_active(db, profile_id, False)
    if not obj:
        raise HTTPException(status_code=404, detail="Profile not found")
    return obj

# ----- GLASS TYPE CRUD -----

@router.post("/glass-types", response_model=GlassTypeOut, status_code=201, dependencies=[Depends(get_current_admin)])
def create_glass_type(payload: GlassTypeCreate, db: Session = Depends(get_db)):
    return crud.create_glass_type(db, payload)

@router.get("/glass-types", response_model=GlassTypePageOut)
def list_glass_types(
    q: str | None = Query(None, description="Cam ismine göre filtre (contains, case-insensitive)"),
    limit: int = Query(50, ge=1, le=200, description="Sayfa başına kayıt (page size)"),
    page: int = Query(1, ge=1, description="1'den başlayan sayfa numarası"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = (current_user.role == "admin")
    offset = (page - 1) * limit

    items, total = get_glass_types_page(
        db=db,
        is_admin=is_admin,
        q=q,
        limit=limit,
        offset=offset,
    )

    total_pages = ceil(total / limit) if total > 0 else 0
    return GlassTypePageOut(
        items=items,
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/glass-types/{glass_type_id}", response_model=GlassTypeOut)
def get_glass_type(
    glass_type_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_glass_type(db, glass_type_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Glass type not found")
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Glass type not found")
    return obj

@router.put("/glass-types/{glass_type_id}", response_model=GlassTypeOut, dependencies=[Depends(get_current_admin)])
def update_glass_type(
    glass_type_id: UUID,
    payload: GlassTypeUpdate,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    existing = crud.get_glass_type(db, glass_type_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Glass type not found")
    old_values = {field: getattr(existing, field, None) for field in PRICE_CHANGE_FIELDS["glass"]}

    obj = crud.update_glass_type(db, glass_type_id, payload)
    if not obj:
        raise HTTPException(status_code=404, detail="Glass type not found")

    new_values = {field: getattr(obj, field, None) for field in PRICE_CHANGE_FIELDS["glass"]}
    changes = _build_price_changes(old_values=old_values, new_values=new_values)
    if changes:
        _emit_price_update_notifications(
            db,
            performed_by=current_admin.id,
            updated_items=[
                {
                    "item_type": "glass",
                    "item_id": str(obj.id),
                    "item_name": obj.cam_isim,
                    "changes": changes,
                }
            ],
        )
        _mark_catalog_price_staleness(db, item_type="glass", item_id=obj.id)
    return obj

@router.delete("/glass-types/{glass_type_id}", status_code=204, dependencies=[Depends(get_current_admin)])
def delete_glass_type(glass_type_id: UUID, db: Session = Depends(get_db)):
    _ensure_master_item_delete_allowed(db, item_type="glass", item_id=glass_type_id)
    deleted = crud.delete_glass_type(db, glass_type_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Glass type not found")
    return

# ----- GLASS TYPE ACTIVATE/DEACTIVATE -----

@router.put("/glass-types/{glass_type_id}/activate", response_model=GlassTypeOut, dependencies=[Depends(get_current_admin)])
def activate_glass_type(glass_type_id: UUID, db: Session = Depends(get_db)):
    obj = set_glass_type_active(db, glass_type_id, True)
    if not obj:
        raise HTTPException(status_code=404, detail="Glass type not found")
    return obj

@router.put("/glass-types/{glass_type_id}/deactivate", response_model=GlassTypeOut, dependencies=[Depends(get_current_admin)])
def deactivate_glass_type(glass_type_id: UUID, db: Session = Depends(get_db)):
    obj = set_glass_type_active(db, glass_type_id, False)
    if not obj:
        raise HTTPException(status_code=404, detail="Glass type not found")
    return obj

# ----- OTHER MATERIAL CRUD -----

@router.post("/other-materials", response_model=OtherMaterialOut, status_code=201, dependencies=[Depends(get_current_admin)])
def create_other_material(payload: OtherMaterialCreate, db: Session = Depends(get_db)):
    try:
        obj = crud.create_other_material(db, payload)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    return _serialize_other_material_out(obj, db)

@router.get("/other-materials", response_model=OtherMaterialPageOut)
def list_other_materials(
    q: str | None = Query(None, description="Diğer malzeme adına göre filtre (contains, case-insensitive)"),
    limit: int = Query(50, ge=1, le=200, description="Sayfa başına kayıt (page size)"),
    page: int = Query(1, ge=1, description="1'den başlayan sayfa numarası"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = (current_user.role == "admin")
    offset = (page - 1) * limit

    items, total = get_other_materials_page(
        db=db,
        is_admin=is_admin,
        q=q,
        limit=limit,
        offset=offset,
    )
    serialized_items = [_serialize_other_material_out(item, db) for item in items]

    total_pages = ceil(total / limit) if total > 0 else 0
    return OtherMaterialPageOut(
        items=serialized_items,
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/other-materials/{material_id}", response_model=OtherMaterialOut)
def get_other_material(
    material_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_other_material(db, material_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Material not found")
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Material not found")
    return _serialize_other_material_out(obj, db)

@router.put("/other-materials/{material_id}", response_model=OtherMaterialOut, dependencies=[Depends(get_current_admin)])
def update_other_material(
    material_id: UUID,
    payload: OtherMaterialCreate,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    existing = crud.get_other_material(db, material_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Material not found")
    old_values = {field: getattr(existing, field, None) for field in PRICE_CHANGE_FIELDS["other_material"]}
    old_variants = get_variants_by_material(db, material_id, only_active=False) if payload.variants is not None else []

    try:
        obj = crud.update_other_material(db, material_id, payload)
    except ValueError as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    if not obj:
        raise HTTPException(status_code=404, detail="Material not found")

    new_values = {field: getattr(obj, field, None) for field in PRICE_CHANGE_FIELDS["other_material"]}
    changes = _build_price_changes(old_values=old_values, new_values=new_values)
    should_mark_stale = False
    if changes:
        _emit_price_update_notifications(
            db,
            performed_by=current_admin.id,
            updated_items=[
                {
                    "item_type": "other_material",
                    "item_id": str(obj.id),
                    "item_name": obj.diger_malzeme_isim,
                    "changes": changes,
                }
            ],
        )
        should_mark_stale = True

    if payload.variants is not None:
        old_price_map = {
            int(row.length_mm): row.unit_price_override
            for row in old_variants
            if bool(getattr(row, "is_active", False))
        }
        new_variants = get_variants_by_material(db, material_id, only_active=False)
        new_price_map = {
            int(row.length_mm): row.unit_price_override
            for row in new_variants
            if bool(getattr(row, "is_active", False))
        }
        variant_changes: dict[str, dict[str, str | None]] = {}
        for length_mm in sorted(set(old_price_map.keys()) | set(new_price_map.keys())):
            field_name = f"length_{length_mm}"
            changes = _build_price_changes(
                old_values={field_name: old_price_map.get(length_mm)},
                new_values={field_name: new_price_map.get(length_mm)},
            )
            if changes:
                variant_changes.update(changes)
        if variant_changes:
            _emit_price_update_notifications(
                db,
                performed_by=current_admin.id,
                updated_items=[
                    {
                        "item_type": "other_material_variant",
                        "item_id": str(obj.id),
                        "item_name": obj.diger_malzeme_isim,
                        "changes": variant_changes,
                    }
                ],
            )
            should_mark_stale = True
    if should_mark_stale:
        _mark_catalog_price_staleness(db, item_type="other_material", item_id=obj.id)
    return _serialize_other_material_out(obj, db)


@router.get("/other-materials/{material_id}/variants", response_model=List[OtherMaterialVariantOut])
def list_other_material_variants(
    material_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    material = crud.get_other_material(db, material_id)
    if not material:
        raise HTTPException(status_code=404, detail="Material not found")
    if current_user.role != "admin" and (material.is_deleted or not material.is_active):
        raise HTTPException(status_code=404, detail="Material not found")
    return _serialize_other_material_variants(material, db)

@router.delete("/other-materials/{material_id}", status_code=204, dependencies=[Depends(get_current_admin)])
def delete_other_material(material_id: UUID, db: Session = Depends(get_db)):
    _ensure_master_item_delete_allowed(db, item_type="other_material", item_id=material_id)
    deleted = crud.delete_other_material(db, material_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Material not found")
    return

# ----- OTHER MATERIAL ACTIVATE/DEACTIVATE -----

@router.put("/other-materials/{material_id}/activate", response_model=OtherMaterialOut, dependencies=[Depends(get_current_admin)])
def activate_other_material(material_id: UUID, db: Session = Depends(get_db)):
    try:
        obj = set_other_material_active(db, material_id, True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not obj:
        raise HTTPException(status_code=404, detail="Material not found")
    return _serialize_other_material_out(obj, db)

@router.put("/other-materials/{material_id}/deactivate", response_model=OtherMaterialOut, dependencies=[Depends(get_current_admin)])
def deactivate_other_material(material_id: UUID, db: Session = Depends(get_db)):
    obj = set_other_material_active(db, material_id, False)
    if not obj:
        raise HTTPException(status_code=404, detail="Material not found")
    return _serialize_other_material_out(obj, db)

# ----- REMOTE (KUMANDA) CRUD -----

@router.post("/remotes", response_model=RemoteOut, status_code=201, dependencies=[Depends(get_current_admin)])
def create_remote(payload: RemoteCreate, db: Session = Depends(get_db)):
    return crud.create_remote(db, payload)

@router.get("/remotes", response_model=RemotePageOut)
def list_remotes(
    q: str | None = Query(None, description="Kumanda adına göre filtre (contains, case-insensitive)"),
    limit: int = Query(50, ge=1, le=200, description="Sayfa başına kayıt (page size)"),
    page: int = Query(1, ge=1, description="1'den başlayan sayfa numarası"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    is_admin = (current_user.role == "admin")
    offset = (page - 1) * limit

    items, total = get_remotes_page(
        db=db,
        is_admin=is_admin,
        q=q,
        limit=limit,
        offset=offset,
    )

    total_pages = ceil(total / limit) if limit > 0 else 0

    return RemotePageOut(
        items=items,
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/remotes/{remote_id}", response_model=RemoteOut)
def get_remote(
    remote_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    obj = crud.get_remote(db, remote_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Remote not found")
    # admin değilse silinmiş/inaktif kayıt görülmesin
    if current_user.role != "admin" and (obj.is_deleted or not obj.is_active):
        raise HTTPException(status_code=404, detail="Remote not found")
    return obj


@router.put("/remotes/{remote_id}", response_model=RemoteOut, dependencies=[Depends(get_current_admin)])
def update_remote(
    remote_id: UUID,
    payload: RemoteCreate,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    existing = crud.get_remote(db, remote_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Remote not found")
    old_values = {field: getattr(existing, field, None) for field in PRICE_CHANGE_FIELDS["remote"]}

    obj = crud.update_remote(db, remote_id, payload)
    if not obj:
        raise HTTPException(status_code=404, detail="Remote not found")

    new_values = {field: getattr(obj, field, None) for field in PRICE_CHANGE_FIELDS["remote"]}
    changes = _build_price_changes(old_values=old_values, new_values=new_values)
    if changes:
        _emit_price_update_notifications(
            db,
            performed_by=current_admin.id,
            updated_items=[
                {
                    "item_type": "remote",
                    "item_id": str(obj.id),
                    "item_name": obj.kumanda_isim,
                    "changes": changes,
                }
            ],
        )
        _mark_catalog_price_staleness(db, item_type="remote", item_id=obj.id)
    return obj


@router.delete("/remotes/{remote_id}", status_code=204, dependencies=[Depends(get_current_admin)])
def delete_remote(remote_id: UUID, db: Session = Depends(get_db)):
    _ensure_master_item_delete_allowed(db, item_type="remote", item_id=remote_id)
    deleted = crud.delete_remote(db, remote_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Remote not found")
    return

# ----- REMOTE ACTIVATE/DEACTIVATE -----

@router.put("/remotes/{remote_id}/activate", response_model=RemoteOut, dependencies=[Depends(get_current_admin)])
def activate_remote(remote_id: UUID, db: Session = Depends(get_db)):
    obj = set_remote_active(db, remote_id, True)
    if not obj:
        raise HTTPException(status_code=404, detail="Remote not found")
    return obj

@router.put("/remotes/{remote_id}/deactivate", response_model=RemoteOut, dependencies=[Depends(get_current_admin)])
def deactivate_remote(remote_id: UUID, db: Session = Depends(get_db)):
    obj = set_remote_active(db, remote_id, False)
    if not obj:
        raise HTTPException(status_code=404, detail="Remote not found")
    return obj


@router.post(
    "/profiles/{profile_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
def publish_profile_as_product(
    profile_id: UUID,
    body: PublishRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        mode = (body.mode if body is not None else None) or "all_variants"
        if mode == "all_variants":
            rows = product_crud.publish_component_products_for_profile(
                db,
                source_id=profile_id,
                description=(body.description if body is not None else None),
                photo_url=(body.photo_url if body is not None else None),
            )
            row = rows[0]
        else:
            source_variant_id = body.source_variant_id if body is not None else None
            row = product_crud.publish_component_product(
                db,
                source_type="profile",
                source_id=profile_id,
                source_variant_id=source_variant_id,
                price_mode=(body.price_mode if body is not None else None),
                description=(body.description if body is not None else None),
                photo_url=(body.photo_url if body is not None else None),
            )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")


@router.post(
    "/glass/{glass_type_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
@router.post(
    "/glass-types/{glass_type_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
def publish_glass_as_product(
    glass_type_id: UUID,
    body: PublishRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.publish_component_product(
            db,
            source_type="glass_type",
            source_id=glass_type_id,
            price_mode=(body.price_mode if body is not None else None),
            description=(body.description if body is not None else None),
            photo_url=(body.photo_url if body is not None else None),
        )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")


@router.post(
    "/materials/{material_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
@router.post(
    "/other-materials/{material_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
def publish_material_as_product(
    material_id: UUID,
    body: PublishRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        mode = (body.mode if body is not None else None) or "single_variant"
        if mode == "all_variants":
            rows = product_crud.publish_component_products_for_other_material(
                db,
                source_id=material_id,
                description=(body.description if body is not None else None),
                photo_url=(body.photo_url if body is not None else None),
            )
            row = rows[0]
        else:
            source_variant_id = body.source_variant_id if body is not None else None
            row = product_crud.publish_component_product(
                db,
                source_type="other_material",
                source_id=material_id,
                source_variant_id=source_variant_id,
                price_mode=(body.price_mode if body is not None else None),
                description=(body.description if body is not None else None),
                photo_url=(body.photo_url if body is not None else None),
            )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")


@router.post(
    "/remotes/{remote_id}/publish",
    response_model=ProductOut,
    status_code=201,
    dependencies=[Depends(get_current_admin)],
)
def publish_remote_as_product(
    remote_id: UUID,
    body: PublishRequest | None = None,
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.publish_component_product(
            db,
            source_type="remote",
            source_id=remote_id,
            price_mode=(body.price_mode if body is not None else None),
            description=(body.description if body is not None else None),
            photo_url=(body.photo_url if body is not None else None),
        )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")


@router.put(
    "/{source_type}/{source_id}/product-settings",
    response_model=ProductOut,
    dependencies=[Depends(get_current_admin)],
)
def update_product_settings_for_source(
    source_type: str,
    source_id: UUID,
    body: ProductSettingsUpdate,
    source_variant_id: UUID | None = Query(default=None),
    price_mode: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.update_product_settings_by_source(
            db,
            source_type=source_type,
            source_id=source_id,
            source_variant_id=source_variant_id,
            price_mode=price_mode,
            description=body.description,
            photo_url=body.photo_url,
            is_marketplace_visible=body.is_marketplace_visible,
        )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)


@router.delete(
    "/{source_type}/{source_id}/unpublish",
    response_model=ProductOut,
    dependencies=[Depends(get_current_admin)],
)
def unpublish_component_product(
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = Query(default=None),
    price_mode: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.unpublish_product_by_source(
            db,
            source_type=source_type,
            source_id=source_id,
            source_variant_id=source_variant_id,
            price_mode=price_mode,
        )
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
        return ProductOut.from_orm(row)
    except ValueError as exc:
        db.rollback()
        raise _product_error_to_http(exc)
