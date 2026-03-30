import os
from decimal import Decimal
from typing import List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, selectinload

from app.models.inventory import InventoryItem
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.system import System, SystemVariant
from app.schemas.catalog import (
    ProfileCreate,
    ProfileUpdate,
    ProfileBulkPricingUpdateIn,
    GlassTypeCreate,
    GlassTypeUpdate,
    OtherMaterialCreate,
)
from app.crud.active import set_active_state  # ✅ is_active toggle helper
from app.crud.other_material_variant import upsert_variants
from app.models.remote import Remote
from app.schemas.catalog import RemoteCreate
from app.services import dealer_product_contract
from app.services.other_materials import (
    resolve_other_material_mode_from_values,
)
from app.services.pricing import resolve_product_source_base_price


def _decimal_gt_zero(value: object) -> bool:
    try:
        return Decimal(str(value or 0)) > Decimal("0")
    except Exception:
        return False


def _inventory_item_stock_map(db: Session, inventory_item_ids: list[UUID]) -> dict[UUID, bool | None]:
    if not inventory_item_ids:
        return {}
    rows = (
        db.query(InventoryItem.id, InventoryItem.current_qty_base)
        .filter(InventoryItem.id.in_(inventory_item_ids))
        .all()
    )
    return {
        row_id: _decimal_gt_zero(current_qty_base)
        for row_id, current_qty_base in rows
    }


def _other_material_stock_map(db: Session, material_ids: list[UUID]) -> dict[UUID, bool | None]:
    if not material_ids:
        return {}

    rows = (
        db.query(InventoryItem.item_id, InventoryItem.current_qty_base)
        .filter(
            InventoryItem.item_type == "other_material",
            InventoryItem.item_id.in_(material_ids),
            InventoryItem.is_active == True,  # noqa: E712
        )
        .all()
    )
    out: dict[UUID, bool | None] = {material_id: None for material_id in material_ids}
    for material_id, current_qty_base in rows:
        has_stock = _decimal_gt_zero(current_qty_base)
        if out.get(material_id) is True:
            continue
        out[material_id] = has_stock
    return out


def _inventory_item_stock_by_item_id(
    db: Session,
    *,
    item_type: str,
    item_ids: list[UUID],
) -> dict[UUID, bool | None]:
    if not item_ids:
        return {}
    rows = (
        db.query(InventoryItem.item_id, InventoryItem.current_qty_base)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id.in_(item_ids),
            InventoryItem.is_active == True,  # noqa: E712
        )
        .all()
    )
    out: dict[UUID, bool | None] = {item_id: None for item_id in item_ids}
    for item_id, current_qty_base in rows:
        has_stock = _decimal_gt_zero(current_qty_base)
        if out.get(item_id) is True:
            continue
        out[item_id] = has_stock
    return out


def _component_source_stock_map(db: Session, products: list[Product]) -> dict[UUID, bool | None]:
    profile_source_ids = [
        product.source_id
        for product in products
        if product.sales_type == "standart" and str(product.source_type or "") == "profile" and product.source_id is not None
    ]
    glass_source_ids = [
        product.source_id
        for product in products
        if product.sales_type == "standart" and str(product.source_type or "") == "glass_type" and product.source_id is not None
    ]
    material_source_ids = [
        product.source_id
        for product in products
        if (
            product.sales_type == "standart"
            and str(product.source_type or "") == "other_material"
            and product.source_id is not None
            and getattr(product, "source_variant_id", None) is None
        )
    ]
    material_variant_products = [
        product
        for product in products
        if (
            product.sales_type == "standart"
            and str(product.source_type or "") == "other_material"
            and product.source_id is not None
            and getattr(product, "source_variant_id", None) is not None
        )
    ]
    remote_source_ids = [
        product.source_id
        for product in products
        if product.sales_type == "standart" and str(product.source_type or "") == "remote" and product.source_id is not None
    ]
    profile_stock_map = _inventory_item_stock_by_item_id(db, item_type="profile", item_ids=profile_source_ids)
    glass_stock_map = _inventory_item_stock_by_item_id(db, item_type="glass", item_ids=glass_source_ids)
    material_stock_map = _other_material_stock_map(db, material_source_ids)
    remote_stock_map = _inventory_item_stock_by_item_id(db, item_type="remote", item_ids=remote_source_ids)

    material_variant_lookup: dict[UUID, int] = {}
    if material_variant_products:
        variant_ids = [
            product.source_variant_id
            for product in material_variant_products
            if getattr(product, "source_variant_id", None) is not None
        ]
        variant_rows = (
            db.query(OtherMaterialVariant.id, OtherMaterialVariant.length_mm)
            .filter(
                OtherMaterialVariant.id.in_(variant_ids),
                OtherMaterialVariant.is_active == True,  # noqa: E712
            )
            .all()
        )
        material_variant_lookup = {variant_id: int(length_mm) for variant_id, length_mm in variant_rows}

    material_variant_stock_map: dict[tuple[UUID, int], bool | None] = {}
    if material_variant_products:
        bindings = {
            (product.source_id, material_variant_lookup.get(product.source_variant_id))
            for product in material_variant_products
            if material_variant_lookup.get(product.source_variant_id) is not None
        }
        if bindings:
            item_ids = list({item_id for item_id, _ in bindings})
            variant_keys = list({str(variant_key) for _, variant_key in bindings})
            inv_rows = (
                db.query(InventoryItem.item_id, InventoryItem.variant_key, InventoryItem.current_qty_base)
                .filter(
                    InventoryItem.item_type == "other_material",
                    InventoryItem.item_id.in_(item_ids),
                    InventoryItem.variant_key.in_(variant_keys),
                    InventoryItem.is_active == True,  # noqa: E712
                )
                .all()
            )
            for item_id, variant_key, current_qty_base in inv_rows:
                if variant_key in (None, ""):
                    continue
                try:
                    normalized_key = int(str(variant_key))
                except ValueError:
                    continue
                material_variant_stock_map[(item_id, normalized_key)] = _decimal_gt_zero(current_qty_base)

    out: dict[UUID, bool | None] = {}
    for product in products:
        source_type = str(product.source_type or "")
        if product.sales_type != "standart":
            out[product.id] = None
        elif source_type == "profile" and product.source_id is not None:
            out[product.id] = profile_stock_map.get(product.source_id)
        elif source_type == "glass_type" and product.source_id is not None:
            out[product.id] = glass_stock_map.get(product.source_id)
        elif source_type == "other_material" and product.source_id is not None:
            source_variant_id = getattr(product, "source_variant_id", None)
            if source_variant_id is None:
                out[product.id] = material_stock_map.get(product.source_id)
            else:
                variant_key = material_variant_lookup.get(source_variant_id)
                out[product.id] = (
                    material_variant_stock_map.get((product.source_id, variant_key))
                    if variant_key is not None
                    else None
                )
        elif source_type == "remote" and product.source_id is not None:
            out[product.id] = remote_stock_map.get(product.source_id)
        else:
            out[product.id] = None
    return out


def _serialize_dealer_catalog_product(
    db: Session,
    *,
    product: Product,
    resolved_price: Decimal,
    in_stock: bool | None,
) -> dict:
    contract = dealer_product_contract.build_dealer_product_contract(
        db,
        product=product,
        cart=None,
    )
    return {
        "id": product.id,
        "display_name": _resolve_catalog_product_display_name(db, product=product),
        "description": product.description,
        "photo_url": product.photo_url,
        "source_type": str(getattr(product, "source_type", "") or ""),
        "source_id": getattr(product, "source_id", None),
        "source_variant_id": getattr(product, "source_variant_id", None),
        "resolved_price": resolved_price,
        "in_stock": in_stock,
        "behavior": contract.behavior,
        "variant_options": [option.dict(exclude_none=True) for option in contract.variant_options],
        "display_unit": contract.display_unit,
        "form_defaults": contract.form_defaults,
    }


def _resolve_catalog_product_display_name(db: Session, *, product: Product) -> str:
    source_type = str(getattr(product, "source_type", "") or "")
    source_id = getattr(product, "source_id", None)
    if source_id is None:
        return str(getattr(product, "name", "") or "")

    if source_type == "profile":
        row = (
            db.query(Profile.profil_isim)
            .filter(Profile.id == source_id, Profile.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is not None and row[0] not in (None, ""):
            base = str(row[0])
            source_variant_id = getattr(product, "source_variant_id", None)
            if source_variant_id is not None:
                variant = (
                    db.query(ProfileLength.length_mm)
                    .filter(
                        ProfileLength.id == source_variant_id,
                        ProfileLength.profile_id == source_id,
                        ProfileLength.is_active == True,  # noqa: E712
                    )
                    .first()
                )
                if variant is not None:
                    return f"{base} / {int(variant[0])} mm"
            return base
    elif source_type == "glass_type":
        row = (
            db.query(GlassType.cam_isim)
            .filter(GlassType.id == source_id, GlassType.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is not None and row[0] not in (None, ""):
            return str(row[0])
    elif source_type == "remote":
        row = (
            db.query(Remote.kumanda_isim)
            .filter(Remote.id == source_id, Remote.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is not None and row[0] not in (None, ""):
            return str(row[0])
    elif source_type == "other_material":
        material = (
            db.query(OtherMaterial.diger_malzeme_isim)
            .filter(OtherMaterial.id == source_id, OtherMaterial.is_deleted == False)  # noqa: E712
            .first()
        )
        base = str(material[0]) if material is not None and material[0] not in (None, "") else ""
        source_variant_id = getattr(product, "source_variant_id", None)
        if source_variant_id is not None:
            variant = (
                db.query(OtherMaterialVariant.label, OtherMaterialVariant.length_mm)
                .filter(
                    OtherMaterialVariant.id == source_variant_id,
                    OtherMaterialVariant.material_id == source_id,
                    OtherMaterialVariant.is_active == True,  # noqa: E712
                )
                .first()
            )
            if variant is not None:
                suffix = str(variant[0]) if variant[0] not in (None, "") else f"{int(variant[1])} mm"
                if base:
                    return f"{base} / {suffix}"
                return suffix
        if base:
            return base

    return str(getattr(product, "name", "") or "")


def get_catalog_systems(
    db: Session,
    *,
    is_admin: bool,
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> Tuple[list[dict], int]:
    query = db.query(System).options(selectinload(System.variants)).filter(System.is_deleted == False)  # noqa: E712

    if not is_admin:
        query = query.filter(
            System.is_active == True,  # noqa: E712
            System.is_published == True,  # noqa: E712
            System.variants.any(
                and_(
                    SystemVariant.is_deleted == False,  # noqa: E712
                    SystemVariant.is_active == True,  # noqa: E712
                    SystemVariant.is_published == True,  # noqa: E712
                )
            ),
        )

    if search:
        like = f"%{search.strip()}%"
        query = query.filter(System.name.ilike(like))

    total = query.order_by(None).count()
    rows = (
        query.order_by(System.sort_index.asc(), System.name.asc(), System.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    items: list[dict] = []
    for system in rows:
        variants = []
        for variant in sorted(
            system.variants,
            key=lambda row: (int(row.sort_index or 0), str(row.created_at or "")),
        ):
            if bool(getattr(variant, "is_deleted", False)):
                continue
            if not is_admin and (not bool(variant.is_active) or not bool(variant.is_published)):
                continue
            variants.append(
                {
                    "id": variant.id,
                    "name": variant.name,
                    "photo_url": variant.photo_url,
                }
            )

        if not is_admin and not variants:
            continue

        items.append(
            {
                "id": system.id,
                "name": system.name,
                "description": system.description,
                "photo_url": system.photo_url,
                "variants": variants,
            }
        )

    return items, total


def get_catalog_products(
    db: Session,
    *,
    is_admin: bool,
    search: str | None = None,
    category: str | None = None,
    pricing_type: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> Tuple[list[dict], int]:
    query = (
        db.query(Product)
        .options(selectinload(Product.variants))
        .filter(
            Product.is_deleted == False,  # noqa: E712
            Product.source_type.isnot(None),
            Product.source_id.isnot(None),
        )
    )

    if not is_admin:
        query = query.filter(
            Product.is_active == True,  # noqa: E712
            Product.is_marketplace_visible == True,  # noqa: E712
        )

    if search:
        like = f"%{search.strip()}%"
        query = query.filter(Product.name.ilike(like))
    if category:
        query = query.filter(Product.category == category.strip())
    if pricing_type:
        query = query.filter(Product.pricing_type == pricing_type)

    total = query.order_by(None).count()
    rows = (
        query.order_by(Product.sort_index.asc(), Product.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    variant_inventory_ids = [
        variant.inventory_item_id
        for product in rows
        for variant in product.variants
        if variant.inventory_item_id is not None
    ]
    variant_stock_map = _inventory_item_stock_map(db, variant_inventory_ids)

    standard_stock_map = _component_source_stock_map(db, rows)

    items: list[dict] = []
    for product in rows:
        is_component_source = (
            getattr(product, "product_type", "component") == "component"
            and getattr(product, "source_type", None) not in (None, "")
            and getattr(product, "source_id", None) is not None
        )
        resolved_price = resolve_product_source_base_price(
            db,
            product=product,
            is_painted=False,
            fallback_zero=True,
        )
        variants = []
        for variant in sorted(
            product.variants,
            key=lambda row: (int(row.sort_index or 0), str(row.created_at or "")),
        ):
            if not is_admin and (not bool(variant.is_active) or not bool(variant.is_marketplace_visible)):
                continue
            variants.append(
                {
                    "id": variant.id,
                    "label": variant.label,
                    "price": variant.price_override if variant.price_override is not None else resolved_price,
                    "attributes": variant.attributes or {},
                    "in_stock": variant_stock_map.get(variant.inventory_item_id),
                }
            )

        if is_admin:
            items.append(
                {
                    "id": product.id,
                    "display_name": _resolve_catalog_product_display_name(db, product=product),
                    "description": product.description,
                    "photo_url": product.photo_url,
                    "source_type": getattr(product, "source_type", None),
                    "source_id": getattr(product, "source_id", None),
                    "source_variant_id": getattr(product, "source_variant_id", None),
                    "resolved_price": resolved_price,
                    "display_unit": getattr(product, "unit", "adet"),
                    "in_stock": standard_stock_map.get(product.id),
                    "variants": variants,
                }
            )
        else:
            items.append(
                _serialize_dealer_catalog_product(
                    db,
                    product=product,
                    resolved_price=resolved_price,
                    in_stock=standard_stock_map.get(product.id),
                )
            )

    return items, total


def get_catalog_combined(
    db: Session,
    *,
    is_admin: bool,
    kind: str = "all",
    search: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> dict:
    normalized_kind = (kind or "all").strip().lower()
    if normalized_kind not in {"all", "system", "product"}:
        raise ValueError("type must be one of: all, system, product")

    systems: list[dict] = []
    products: list[dict] = []
    total_systems = 0
    total_products = 0

    if normalized_kind in {"all", "system"}:
        systems, total_systems = get_catalog_systems(
            db,
            is_admin=is_admin,
            search=search,
            page=page,
            page_size=page_size,
        )

    if normalized_kind in {"all", "product"}:
        products, total_products = get_catalog_products(
            db,
            is_admin=is_admin,
            search=search,
            category=None,
            pricing_type=None,
            page=page,
            page_size=page_size,
        )

    return {
        "systems": systems,
        "products": products,
        "total_systems": total_systems,
        "total_products": total_products,
    }


def _normalize_lengths_mm(values: List[int]) -> List[int]:
    normalized: List[int] = []
    for v in values:
        if isinstance(v, bool):
            raise ValueError("lengths_mm must be integers")
        if isinstance(v, float) and not v.is_integer():
            raise ValueError("lengths_mm must be integers")
        iv = int(v)
        if iv <= 0:
            raise ValueError("lengths_mm must be positive")
        normalized.append(iv)
    return sorted(set(normalized))


def get_profile_lengths_mm(db: Session, profile_id: UUID) -> List[int]:
    rows = (
        db.query(ProfileLength.length_mm)
        .filter(
            ProfileLength.profile_id == profile_id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .order_by(ProfileLength.length_mm.asc())
        .all()
    )
    return [int(r[0]) for r in rows]


def get_profile_length_variants(db: Session, profile_id: UUID) -> list[dict]:
    rows = (
        db.query(ProfileLength.id, ProfileLength.length_mm)
        .filter(
            ProfileLength.profile_id == profile_id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .order_by(ProfileLength.length_mm.asc(), ProfileLength.created_at.asc())
        .all()
    )
    return [
        {
            "id": row_id,
            "length_mm": int(length_mm),
            "label": f"{int(length_mm)} mm",
        }
        for row_id, length_mm in rows
    ]


def replace_profile_lengths_mm(db: Session, profile_id: UUID, lengths_mm: List[int]) -> List[int]:
    normalized = _normalize_lengths_mm(lengths_mm)

    existing = (
        db.query(ProfileLength)
        .filter(ProfileLength.profile_id == profile_id)
        .all()
    )
    by_len = {int(r.length_mm): r for r in existing}
    keep = set(normalized)

    for length in normalized:
        row = by_len.get(length)
        if row is None:
            db.add(ProfileLength(profile_id=profile_id, length_mm=length, is_active=True))
        else:
            if not bool(getattr(row, "is_active", True)):
                row.is_active = True

    for row in existing:
        if int(row.length_mm) not in keep:
            db.delete(row)

    db.commit()
    return normalized


# ----- PROFILE CRUD -----

def get_profile_by_code(db: Session, code: str) -> Optional[Profile]:
    return db.query(Profile).filter(Profile.profil_kodu == code).first()


def create_profile(db: Session, payload: ProfileCreate) -> Profile:
    obj = Profile(**payload.dict())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def get_profiles(db: Session) -> List[Profile]:
    return (
        db.query(Profile)
        .filter(Profile.is_deleted == False, Profile.is_active == True)  # noqa: E712
        .order_by(Profile.profil_isim.asc())
        .all()
    )


def get_profile(db: Session, profile_id: UUID) -> Optional[Profile]:
    # Tekil getirirken is_active filtresi uygulanmaz (silinmemiş olması yeterli)
    return (
        db.query(Profile)
        .filter(Profile.id == profile_id, Profile.is_deleted == False)  # noqa: E712
        .first()
    )


def update_profile(db: Session, profile_id: UUID, payload: ProfileUpdate, commit: bool = True) -> Optional[Profile]:
    obj = get_profile(db, profile_id)
    if not obj:
        return None
    old_code = obj.profil_kodu
    old_photo_path = obj.profil_kesit_fotograf
    data = payload.dict(exclude_unset=True)
    for field, value in data.items():
        setattr(obj, field, value)

    # Profil kodu değişmişse varsa mevcut fotoğrafı yeni ada taşı
    new_code = getattr(obj, "profil_kodu", old_code)
    if (
        old_photo_path
        and new_code
        and old_code != new_code
    ):
        directory = os.path.dirname(old_photo_path) or "."
        _, ext = os.path.splitext(old_photo_path)
        new_photo_path = os.path.join(directory, f"{new_code}{ext}")
        try:
            if os.path.exists(old_photo_path):
                os.rename(old_photo_path, new_photo_path)
                obj.profil_kesit_fotograf = new_photo_path
        except OSError:
            pass
    if commit:
        db.commit()
        db.refresh(obj)
    else:
        db.flush()
    return obj


def bulk_update_profile_prices(db: Session, payload: ProfileBulkPricingUpdateIn) -> dict:
    targets = list(dict.fromkeys(payload.targets or []))
    if not targets:
        raise ValueError("`targets` boş olamaz.")

    if payload.operation == "set":
        if "press" in targets and payload.press_price is None:
            raise ValueError("`operation=set` için `targets` içinde `press` varsa `press_price` zorunlu.")
        if "painted" in targets and payload.painted_price is None:
            raise ValueError("`operation=set` için `targets` içinde `painted` varsa `painted_price` zorunlu.")
    else:
        if payload.value is None:
            raise ValueError("`increase_*` operasyonları için `value` zorunlu.")

    query = db.query(Profile).filter(Profile.is_deleted == False)  # noqa: E712
    requested_ids: set[UUID] = set()
    if payload.profile_ids:
        requested_ids = set(payload.profile_ids)
        query = query.filter(Profile.id.in_(list(requested_ids)))

    profiles = query.all()
    updated_ids = {profile.id for profile in profiles}
    skipped_count = len(requested_ids - updated_ids) if requested_ids else 0

    for profile in profiles:
        for target in targets:
            attr = "press_price" if target == "press" else "painted_price"
            current_value = getattr(profile, attr, None)
            current_numeric = float(current_value) if current_value is not None else 0.0

            if payload.operation == "set":
                new_value = payload.press_price if target == "press" else payload.painted_price
                setattr(profile, attr, float(new_value) if new_value is not None else None)
            elif payload.operation == "increase_percent":
                ratio = float(payload.value) / 100.0
                setattr(profile, attr, current_numeric * (1.0 + ratio))
            else:  # increase_amount
                setattr(profile, attr, current_numeric + float(payload.value))

    db.commit()
    return {
        "updated_count": len(profiles),
        "skipped_count": skipped_count,
        "updated_profile_ids": [profile.id for profile in profiles],
    }


def delete_profile(db: Session, profile_id: UUID) -> None:
    db.query(Profile).filter(Profile.id == profile_id).delete()
    db.commit()


# ----- GLASS TYPE CRUD -----

def create_glass_type(db: Session, payload: GlassTypeCreate) -> GlassType:
    obj = GlassType(**payload.dict())
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def get_glass_types(db: Session) -> List[GlassType]:
    return (
        db.query(GlassType)
        .filter(GlassType.is_deleted == False, GlassType.is_active == True)  # noqa: E712
        .order_by(GlassType.cam_isim.asc())
        .all()
    )


def get_glass_type(db: Session, glass_type_id: UUID) -> Optional[GlassType]:
    # Tekil getirirken is_active filtresi uygulanmaz (silinmemiş olması yeterli)
    return (
        db.query(GlassType)
        .filter(GlassType.id == glass_type_id, GlassType.is_deleted == False)  # noqa: E712
        .first()
    )


def update_glass_type(db: Session, glass_type_id: UUID, payload: GlassTypeUpdate) -> Optional[GlassType]:
    obj = get_glass_type(db, glass_type_id)
    if not obj:
        return None
    for field, value in payload.dict(exclude_unset=True).items():
        setattr(obj, field, value)
    db.commit()
    db.refresh(obj)
    return obj


def delete_glass_type(db: Session, glass_type_id: UUID) -> bool:
    deleted = db.query(GlassType).filter(GlassType.id == glass_type_id).delete()
    db.commit()
    return bool(deleted)


# ----- OTHER MATERIAL CRUD -----

def create_other_material(db: Session, payload: OtherMaterialCreate) -> OtherMaterial:
    data = payload.dict(exclude={"variants"})
    variants_payload = payload.variants
    mode = resolve_other_material_mode_from_values(
        varyantli=data.get("varyantli"),
        satis_turu=data.get("satis_turu"),
        optimizasyon_turu=data.get("optimizasyon_turu"),
        birim=data.get("birim"),
        strict=True,
    )
    _ensure_other_material_has_active_variants_for_write(
        db,
        mode=mode,
        variants_payload=variants_payload,
    )
    data["varyantli"] = mode.varyantli
    data["satis_turu"] = mode.satis_turu
    data["optimizasyon_turu"] = mode.optimizasyon_turu
    obj = OtherMaterial(**data)
    db.add(obj)
    db.flush()
    if variants_payload is not None:
        upsert_variants(db, obj.id, [row.dict() for row in variants_payload])
    db.commit()
    db.refresh(obj)
    return obj


def get_other_materials(db: Session) -> List[OtherMaterial]:
    return (
        db.query(OtherMaterial)
        .filter(OtherMaterial.is_deleted == False, OtherMaterial.is_active == True)  # noqa: E712
        .order_by(OtherMaterial.diger_malzeme_isim.asc())
        .all()
    )


def get_other_material(db: Session, material_id: UUID) -> Optional[OtherMaterial]:
    # Tekil getirirken is_active filtresi uygulanmaz (silinmemiş olması yeterli)
    return (
        db.query(OtherMaterial)
        .filter(OtherMaterial.id == material_id, OtherMaterial.is_deleted == False)  # noqa: E712
        .first()
    )


def _has_active_other_material_variant(db: Session, material_id: UUID) -> bool:
    return (
        db.query(OtherMaterialVariant.id)
        .filter(
            OtherMaterialVariant.material_id == material_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .first()
        is not None
    )


def _ensure_other_material_can_be_active(db: Session, material: OtherMaterial) -> None:
    mode = resolve_other_material_mode_from_values(
        varyantli=getattr(material, "varyantli", None),
        satis_turu=getattr(material, "satis_turu", None),
        optimizasyon_turu=getattr(material, "optimizasyon_turu", None),
        birim=getattr(material, "birim", None),
        strict=False,
    )
    if mode.varyantli and not _has_active_other_material_variant(db, material.id):
        raise ValueError("varyantli materials require at least one active variant before activation")


def _ensure_other_material_has_active_variants_for_write(
    db: Session,
    *,
    mode,
    variants_payload,
    existing_material_id: Optional[UUID] = None,
) -> None:
    if not bool(getattr(mode, "varyantli", False)):
        return

    if variants_payload is not None:
        if not variants_payload:
            raise ValueError("other materials require at least one active variant")
        return
    if existing_material_id is None or not _has_active_other_material_variant(db, existing_material_id):
        raise ValueError("other materials require at least one active variant")


def update_other_material(db: Session, material_id: UUID, payload: OtherMaterialCreate) -> Optional[OtherMaterial]:
    obj = get_other_material(db, material_id)
    if not obj:
        return None
    data = payload.dict(exclude={"variants"})
    variants_payload = payload.variants
    mode = resolve_other_material_mode_from_values(
        varyantli=data.get("varyantli"),
        satis_turu=data.get("satis_turu"),
        optimizasyon_turu=data.get("optimizasyon_turu"),
        birim=data.get("birim"),
        strict=True,
    )
    _ensure_other_material_has_active_variants_for_write(
        db,
        mode=mode,
        variants_payload=variants_payload,
        existing_material_id=obj.id,
    )
    data["varyantli"] = mode.varyantli
    data["satis_turu"] = mode.satis_turu
    data["optimizasyon_turu"] = mode.optimizasyon_turu
    for field, value in data.items():
        setattr(obj, field, value)
    if variants_payload is not None:
        upsert_variants(db, obj.id, [row.dict() for row in variants_payload])
    db.commit()
    db.refresh(obj)
    return obj


def delete_other_material(db: Session, material_id: UUID) -> bool:
    deleted = db.query(OtherMaterial).filter(OtherMaterial.id == material_id).delete()
    db.commit()
    return bool(deleted)


# ------- PROFILE (paginated) -------

def get_profiles_page(
    db: Session,
    is_admin: bool,
    q: Optional[str],
    limit: int,
    offset: int,
) -> Tuple[List[Profile], int]:
    """
    Liste ucu: her zaman is_deleted = False ve is_active = True
    q varsa profil_isim veya profil_kodu ILIKE ile aranır.
    """
    base_q = db.query(Profile).filter(
        Profile.is_deleted == False,  # noqa: E712
        Profile.is_active == True,    # noqa: E712
    )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(
            or_(Profile.profil_isim.ilike(like), Profile.profil_kodu.ilike(like))
        )

    total = base_q.order_by(None).count()
    items = (
        base_q.order_by(Profile.profil_isim.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


# ------- GLASS TYPE (paginated) -------

def get_glass_types_page(
    db: Session,
    is_admin: bool,
    q: Optional[str],
    limit: int,
    offset: int,
) -> Tuple[List[GlassType], int]:
    """
    Liste ucu: her zaman is_deleted = False ve is_active = True
    q varsa cam_isim ILIKE ile aranır.
    """
    base_q = db.query(GlassType).filter(
        GlassType.is_deleted == False,  # noqa: E712
        GlassType.is_active == True,    # noqa: E712
    )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(GlassType.cam_isim.ilike(like))

    total = base_q.order_by(None).count()
    items = (
        base_q.order_by(GlassType.cam_isim.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


# ------- OTHER MATERIAL (paginated) -------

def get_other_materials_page(
    db: Session,
    is_admin: bool,
    q: Optional[str],
    limit: int,
    offset: int,
) -> Tuple[List[OtherMaterial], int]:
    """
    Liste ucu: her zaman is_deleted = False ve is_active = True
    q varsa diger_malzeme_isim ILIKE ile aranır.
    """
    base_q = db.query(OtherMaterial).filter(
        OtherMaterial.is_deleted == False,  # noqa: E712
        OtherMaterial.is_active == True,    # noqa: E712
    )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(OtherMaterial.diger_malzeme_isim.ilike(like))

    total = base_q.order_by(None).count()
    items = (
        base_q.order_by(OtherMaterial.diger_malzeme_isim.asc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


# ---------------------------
# REMOTE (Kumanda) - CRUD
# ---------------------------

def create_remote(db: Session, payload: RemoteCreate) -> Remote:
    obj = Remote(
        kumanda_isim=payload.kumanda_isim,
        price=payload.price,
        kapasite=payload.kapasite,
    )
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def get_remotes_page(
    db: Session,
    is_admin: bool,
    q: Optional[str],
    limit: int,
    offset: int,
) -> Tuple[List[Remote], int]:
    """
    Liste ucu: her zaman is_deleted = False ve is_active = True
    q varsa kumanda_isim ILIKE ile aranır.
    """
    base_q = db.query(Remote).filter(
        Remote.is_deleted == False,  # noqa: E712
        Remote.is_active == True,    # noqa: E712
    )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(Remote.kumanda_isim.ilike(like))

    total = base_q.order_by(None).count()
    items = (
        base_q.order_by(Remote.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )

    return items, total


def get_remote(db: Session, remote_id: UUID) -> Optional[Remote]:
    # Tekil getirirken is_active filtresi uygulanmaz (silinmemiş olması yeterli)
    return (
        db.query(Remote)
        .filter(Remote.id == remote_id, Remote.is_deleted == False)  # noqa: E712
        .first()
    )


def update_remote(db: Session, remote_id: UUID, payload: RemoteCreate) -> Optional[Remote]:
    obj = db.query(Remote).filter(Remote.id == remote_id, Remote.is_deleted == False).first()  # noqa: E712
    if not obj:
        return None

    obj.kumanda_isim = payload.kumanda_isim
    obj.price = payload.price
    obj.kapasite = payload.kapasite

    db.commit()
    db.refresh(obj)
    return obj


def delete_remote(db: Session, remote_id: UUID) -> bool:
    """
    Soft delete: is_deleted=True, is_active=False
    """
    obj = db.query(Remote).filter(Remote.id == remote_id, Remote.is_deleted == False).first()  # noqa: E712
    if not obj:
        return False

    obj.is_deleted = True
    obj.is_active = False

    db.commit()
    return True


# ------------------------------
# ✅ is_active toggle helpers
# ------------------------------

def set_profile_active(db: Session, profile_id: UUID, active: bool):
    return set_active_state(db, Profile, profile_id, active)


def set_glass_type_active(db: Session, glass_type_id: UUID, active: bool):
    return set_active_state(db, GlassType, glass_type_id, active)


def set_other_material_active(db: Session, material_id: UUID, active: bool):
    obj = db.query(OtherMaterial).filter(
        OtherMaterial.id == material_id,
        OtherMaterial.is_deleted == False,  # noqa: E712
    ).first()
    if not obj:
        return None
    if active:
        _ensure_other_material_can_be_active(db, obj)
    obj.is_active = active
    db.add(obj)
    db.commit()
    db.refresh(obj)
    return obj


def set_remote_active(db: Session, remote_id: UUID, active: bool):
    return set_active_state(db, Remote, remote_id, active)
