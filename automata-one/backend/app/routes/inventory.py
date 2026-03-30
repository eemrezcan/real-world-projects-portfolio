from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from math import ceil
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import inventory as inventory_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.glass_type import GlassType
from app.models.inventory import InventoryItem, InventoryMovement
from app.models.other_material import OtherMaterial
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.remote import Remote
from app.schemas.inventory import (
    InventoryConfigOut,
    InventoryConfigUpdate,
    InventoryItemOut,
    InventoryItemPageOut,
    InventoryItemProfileUpsertIn,
    InventoryMovementPageOut,
    InventoryMovementOut,
    ItemType,
    ManualInventoryItemCreateIn,
    ManualInventoryItemCreateOut,
    ManualInventoryMovementIn,
    ManualCartDeductIn,
    MovementGroup,
    MovementType,
    CartInventoryTxOut,
)
from app.services.inventory import (
    apply_manual_movement,
    deduct_project_inventory,
    ensure_catalog_inventory_items,
    upsert_profile_item_config,
)
from app.services.other_materials import resolve_other_material_mode
from app.services.pricing import resolve_product_source_base_price

router = APIRouter(
    prefix="/api/inventory",
    tags=["Inventory"],
    dependencies=[Depends(get_current_admin)],
)

_ALLOWED_STOCK_STATUSES: tuple[str, ...] = ("negative", "out_of_stock", "low_stock", "ok")


def _derive_stock_status(current_qty_base: float, min_qty_base: float) -> str:
    if current_qty_base < 0:
        return "negative"
    if current_qty_base == 0:
        return "out_of_stock"
    if current_qty_base <= min_qty_base:
        return "low_stock"
    return "ok"


def _derive_movement_group(movement_type: str, qty_delta_base: float) -> str:
    normalized = str(movement_type or "").upper()
    if normalized in {"IN", "RELEASE"}:
        return "incoming"
    if normalized in {"OUT", "RESERVE"}:
        return "outgoing"
    if qty_delta_base > 0:
        return "incoming"
    if qty_delta_base < 0:
        return "outgoing"
    return "neutral"


def _parse_status_in_param(status_in: Optional[str]) -> Optional[list[str]]:
    if status_in is None:
        return None

    parts = [part.strip() for part in status_in.split(",")]
    if not parts or any(not part for part in parts):
        raise ValueError("status_in must be a comma-separated list of non-empty values")

    parsed: list[str] = []
    for part in parts:
        if part not in _ALLOWED_STOCK_STATUSES:
            raise ValueError(
                "Invalid status_in value. Allowed: negative,out_of_stock,low_stock,ok"
            )
        if part not in parsed:
            parsed.append(part)
    return parsed


def _to_item_payload(db: Session, inv_items: list) -> None:
    if not inv_items:
        return

    profile_ids = [x.item_id for x in inv_items if x.item_type == "profile"]
    glass_ids = [x.item_id for x in inv_items if x.item_type == "glass"]
    remote_ids = [x.item_id for x in inv_items if x.item_type == "remote"]
    material_ids = [x.item_id for x in inv_items if x.item_type == "other_material"]
    product_item_ids = [x.item_id for x in inv_items if x.item_type == "product"]

    profiles = {}
    if profile_ids:
        profile_rows = (
            db.query(Profile)
            .filter(
                Profile.id.in_(profile_ids),
                Profile.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        profiles = {row.id: row for row in profile_rows}

    glasses = {}
    if glass_ids:
        glass_rows = (
            db.query(GlassType)
            .filter(
                GlassType.id.in_(glass_ids),
                GlassType.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        glasses = {row.id: row for row in glass_rows}

    remotes = {}
    if remote_ids:
        remote_rows = (
            db.query(Remote)
            .filter(
                Remote.id.in_(remote_ids),
                Remote.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        remotes = {row.id: row for row in remote_rows}

    materials = {}
    if material_ids:
        material_rows = (
            db.query(OtherMaterial)
            .filter(
                OtherMaterial.id.in_(material_ids),
                OtherMaterial.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        materials = {row.id: row for row in material_rows}

    products = {}
    if product_item_ids:
        product_rows = (
            db.query(Product)
            .filter(
                Product.id.in_(product_item_ids),
                Product.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        products = {row.id: row for row in product_rows}

    product_variants = {}
    variant_products = {}
    if product_item_ids:
        variant_rows = (
            db.query(ProductVariant, Product)
            .join(Product, Product.id == ProductVariant.product_id)
            .filter(
                ProductVariant.id.in_(product_item_ids),
                Product.is_deleted == False,  # noqa: E712
            )
            .all()
        )
        for variant, product in variant_rows:
            product_variants[variant.id] = variant
            variant_products[variant.id] = product

    for inv_item in inv_items:
        current_qty_base = float(inv_item.current_qty_base or 0)
        min_qty_base = float(inv_item.min_qty_base or 0)
        setattr(inv_item, "gap_to_min", current_qty_base - min_qty_base)
        setattr(inv_item, "stock_status", _derive_stock_status(current_qty_base, min_qty_base))

        payload = None
        if inv_item.item_type == "profile":
            row = profiles.get(inv_item.item_id)
            if row is not None:
                payload = {
                    "id": str(row.id),
                    "profil_kodu": row.profil_kodu,
                    "profil_isim": row.profil_isim,
                    "profil_kesit_fotograf": row.profil_kesit_fotograf,
                    "birim_agirlik": float(row.birim_agirlik),
                }
        elif inv_item.item_type == "glass":
            row = glasses.get(inv_item.item_id)
            if row is not None:
                payload = {
                    "id": str(row.id),
                    "cam_isim": row.cam_isim,
                    "thickness_mm": float(row.thickness_mm),
                    "belirtec_1": row.belirtec_1,
                    "belirtec_2": row.belirtec_2,
                }
        elif inv_item.item_type == "remote":
            row = remotes.get(inv_item.item_id)
            if row is not None:
                payload = {
                    "id": str(row.id),
                    "kumanda_isim": row.kumanda_isim,
                    "price": float(row.price),
                    "kapasite": row.kapasite,
                }
        elif inv_item.item_type == "other_material":
            row = materials.get(inv_item.item_id)
            if row is not None:
                mode = resolve_other_material_mode(row)
                payload = {
                    "id": str(row.id),
                    "diger_malzeme_isim": row.diger_malzeme_isim,
                    "birim": row.birim,
                    "birim_agirlik": float(row.birim_agirlik),
                    "varyantli": mode.varyantli,
                    "satis_turu": mode.satis_turu,
                    "optimizasyon_turu": mode.optimizasyon_turu,
                    "unit_price": float(row.unit_price or 0),
                }
        elif inv_item.item_type == "product":
            variant = product_variants.get(inv_item.item_id)
            if variant is not None:
                product = variant_products.get(inv_item.item_id)
                if product is not None:
                    is_component_source = (
                        getattr(product, "product_type", None) == "component"
                        and getattr(product, "source_type", None) not in (None, "")
                        and getattr(product, "source_id", None) is not None
                    )
                    resolved_price = resolve_product_source_base_price(
                        db,
                        product=product,
                        is_painted=False,
                        fallback_zero=True,
                    )
                    payload = {
                        "id": str(product.id),
                        "product_id": str(product.id),
                        "product_variant_id": str(variant.id),
                        "name": product.name,
                        "variant_label": variant.label,
                        "sku": variant.sku,
                        "product_type": product.product_type,
                        "source_type": product.source_type,
                        "source_id": str(product.source_id) if product.source_id else None,
                        "pricing_type": None if is_component_source else product.pricing_type,
                        "sales_type": None if is_component_source else product.sales_type,
                        "unit": product.unit,
                        "base_price": None if is_component_source else float(variant.price_override or resolved_price or 0),
                        "resolved_price": float(resolved_price or 0),
                    }
            else:
                row = products.get(inv_item.item_id)
                if row is not None:
                    is_component_source = (
                        getattr(row, "product_type", None) == "component"
                        and getattr(row, "source_type", None) not in (None, "")
                        and getattr(row, "source_id", None) is not None
                    )
                    resolved_price = resolve_product_source_base_price(
                        db,
                        product=row,
                        is_painted=False,
                        fallback_zero=True,
                    )
                    payload = {
                        "id": str(row.id),
                        "product_id": str(row.id),
                        "product_variant_id": None,
                        "name": row.name,
                        "variant_label": None,
                        "sku": None,
                        "product_type": row.product_type,
                        "source_type": row.source_type,
                        "source_id": str(row.source_id) if row.source_id else None,
                        "pricing_type": None if is_component_source else row.pricing_type,
                        "sales_type": None if is_component_source else row.sales_type,
                        "unit": row.unit,
                        "base_price": None if is_component_source else float(resolved_price or 0),
                        "resolved_price": float(resolved_price or 0),
                    }

        inv_item.item = payload


def _build_page_response(*, items: list, total: int, page: int, limit: int) -> dict:
    total_pages = ceil(total / limit) if total > 0 else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "has_next": (page < total_pages) if total_pages > 0 else False,
        "has_prev": (page > 1) and (total_pages > 0),
    }


def _to_movement_payload(db: Session, movements: list) -> None:
    if not movements:
        return

    tenant_ids = {movement.tenant_id for movement in movements if movement.tenant_id}
    tenants = {}
    if tenant_ids:
        tenant_rows = db.query(AppUser).filter(AppUser.id.in_(tenant_ids)).all()
        tenants = {tenant.id: tenant for tenant in tenant_rows}

    inventory_item_ids = {movement.inventory_item_id for movement in movements if movement.inventory_item_id}
    inv_items = []
    inv_item_map = {}
    if inventory_item_ids:
        inv_items = db.query(InventoryItem).filter(InventoryItem.id.in_(inventory_item_ids)).all()
        _to_item_payload(db, inv_items)
        inv_item_map = {item.id: item for item in inv_items}

    for movement in movements:
        setattr(
            movement,
            "movement_group",
            _derive_movement_group(
                movement.movement_type,
                float(movement.qty_delta_base or 0),
            ),
        )
        tenant = tenants.get(movement.tenant_id)
        if tenant is None:
            setattr(movement, "tenant", None)
        else:
            setattr(
                movement,
                "tenant",
                {
                    "id": tenant.id,
                    "username": tenant.username,
                    "name": tenant.name,
                    "email": tenant.email,
                    "role": tenant.role,
                    "city": tenant.city,
                },
            )

        inv_item = inv_item_map.get(movement.inventory_item_id)
        if inv_item is None:
            setattr(movement, "inventory_item", None)
            setattr(movement, "inventory_item_type", None)
            setattr(movement, "inventory_item_variant_key", None)
            continue

        setattr(movement, "inventory_item", inv_item)
        setattr(movement, "inventory_item_type", inv_item.item_type)
        if inv_item.item_type == "profile":
            setattr(movement, "inventory_item_variant_key", inv_item.variant_key)
        else:
            setattr(movement, "inventory_item_variant_key", None)


@router.get("/items", response_model=InventoryItemPageOut)
def list_inventory_items(
    item_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None, min_length=1),
    sort_by: Optional[
        Literal[
            "created_at",
            "updated_at",
            "current_qty_base",
            "min_qty_base",
            "stock_status",
            "gap_to_min",
        ]
    ] = Query(None),
    sort_dir: Literal["asc", "desc"] = Query("desc"),
    status_in: Optional[str] = Query(None),
    below_min_only: bool = Query(False),
    current_qty_gte: Optional[float] = Query(None),
    current_qty_lte: Optional[float] = Query(None),
    min_qty_gte: Optional[float] = Query(None),
    min_qty_lte: Optional[float] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    try:
        parsed_status_in = _parse_status_in_param(status_in)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    offset = (page - 1) * limit
    items, total = inventory_crud.get_items_page(
        db,
        item_type=item_type,
        q=q,
        sort_by=sort_by,
        sort_dir=sort_dir,
        status_in=parsed_status_in,
        below_min_only=below_min_only,
        current_qty_gte=current_qty_gte,
        current_qty_lte=current_qty_lte,
        min_qty_gte=min_qty_gte,
        min_qty_lte=min_qty_lte,
        limit=limit,
        offset=offset,
    )
    _to_item_payload(db, items)
    return _build_page_response(items=items, total=total, page=page, limit=limit)


@router.get("/items/{inventory_item_id}", response_model=InventoryItemOut)
def get_inventory_item(
    inventory_item_id: UUID,
    db: Session = Depends(get_db),
):
    obj = inventory_crud.get_item_by_id(db, inventory_item_id=inventory_item_id)
    if not obj:
        raise HTTPException(status_code=404, detail="Inventory item not found")

    _to_item_payload(db, [obj])
    return obj


@router.get("/movements", response_model=InventoryMovementPageOut)
def list_inventory_movements(
    cart_id: Optional[UUID] = Query(None),
    inventory_item_id: Optional[UUID] = Query(None),
    item_type: Optional[ItemType] = Query(None),
    movement_type: Optional[MovementType] = Query(None),
    movement_group: Optional[MovementGroup] = Query(None),
    date_from: Optional[datetime] = Query(None),
    date_to: Optional[datetime] = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")

    offset = (page - 1) * limit
    try:
        items, total = inventory_crud.get_movements_page(
            db,
            cart_id=cart_id,
            inventory_item_id=inventory_item_id,
            item_type=item_type,
            movement_type=movement_type,
            movement_group=movement_group,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    _to_movement_payload(db, items)
    return _build_page_response(items=items, total=total, page=page, limit=limit)


@router.put("/items/profile/{profile_id}", response_model=InventoryItemOut)
def upsert_profile_inventory_item(
    profile_id: UUID,
    payload: InventoryItemProfileUpsertIn,
    db: Session = Depends(get_db),
):
    profile = db.query(Profile).filter(Profile.id == profile_id, Profile.is_deleted == False).first()  # noqa: E712
    if not profile:
        raise HTTPException(status_code=404, detail="Profile not found")

    try:
        item = upsert_profile_item_config(db, profile_id=profile_id, payload=payload)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    _to_item_payload(db, [item])
    return item


@router.post("/movements/manual", response_model=InventoryMovementOut)
def create_manual_inventory_movement(
    payload: ManualInventoryMovementIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_admin),
):
    try:
        return apply_manual_movement(db, actor=current_user, payload=payload)
    except ValueError as exc:
        message = str(exc)
        if message.startswith("Stok kartı bulunamadı"):
            raise HTTPException(status_code=404, detail=message)
        raise HTTPException(status_code=400, detail=message)


@router.post("/items/create-manual", response_model=ManualInventoryItemCreateOut)
def create_manual_inventory_item(
    payload: ManualInventoryItemCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_admin),
):
    try:
        created_items, skipped_keys = ensure_catalog_inventory_items(
            db,
            item_type=payload.item_type,
            item_id=payload.item_id,
            variant_keys=payload.variant_keys,
            min_qty_base=Decimal(str(payload.min_qty_base)),
            current_qty_base=Decimal(str(payload.current_qty_base)),
        )

        if created_items:
            _to_item_payload(db, created_items)

        movement_count = 0
        current_qty_decimal = Decimal(str(payload.current_qty_base))
        if current_qty_decimal > Decimal("0"):
            for item in created_items:
                movement = InventoryMovement(
                    tenant_id=current_user.id,
                    inventory_item_id=item.id,
                    movement_type="ADJUST",
                    reason="INITIAL_STOCK",
                    source_type="initial_load",
                    qty_delta_base=current_qty_decimal,
                    balance_before_base=Decimal("0"),
                    balance_after_base=current_qty_decimal,
                    batch_id=None,
                    cart_id=None,
                    idempotency_key=f"initial-{item.id}",
                    note="Manuel stok kartı oluşturma - başlangıç miktarı",
                    created_by=current_user.id,
                )
                db.add(movement)
                movement_count += 1

        if not created_items and skipped_keys:
            db.rollback()
            raise HTTPException(
                status_code=409,
                detail={
                    "message": "All requested inventory cards already exist",
                    "created": [],
                    "skipped": skipped_keys,
                    "initial_movements": 0,
                },
            )

        db.commit()
        return ManualInventoryItemCreateOut(
            created=created_items,
            skipped=skipped_keys,
            initial_movements=movement_count,
        )
    except HTTPException:
        raise
    except ValueError as exc:
        db.rollback()
        message = str(exc)
        if message.endswith("not found"):
            raise HTTPException(status_code=404, detail=message)
        raise HTTPException(status_code=400, detail=message)
    except Exception:
        db.rollback()
        raise


@router.get("/config", response_model=InventoryConfigOut)
def get_inventory_config(db: Session = Depends(get_db)):
    cfg = inventory_crud.get_inventory_config(db)
    if cfg is None:
        return InventoryConfigOut(stock_deduction_mode="auto")
    return cfg


@router.put("/config", response_model=InventoryConfigOut)
def update_inventory_config(
    payload: InventoryConfigUpdate,
    db: Session = Depends(get_db),
):
    cfg = inventory_crud.upsert_inventory_config(db, mode=payload.stock_deduction_mode)
    return cfg


@router.post("/deduct-cart/{cart_id}", response_model=CartInventoryTxOut)
def deduct_project_inventory_endpoint(
    cart_id: UUID,
    payload: ManualCartDeductIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_admin),
):
    try:
        return deduct_project_inventory(
            db,
            cart_id=cart_id,
            actor=current_user,
            stock_resolution=payload.stock_resolution,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
