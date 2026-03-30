from __future__ import annotations

from decimal import Decimal
from typing import Optional
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.models.glass_type import GlassType
from app.models.inventory import InventoryItem
from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.remote import Remote
from app.schemas.product import ProductCreate, ProductUpdate, ProductVariantCreate, ProductVariantUpdate
from app.services.other_materials import resolve_other_material_mode
from app.services.pricing import resolve_product_source_base_price


DEFAULT_PRICE_MODE = "default"
PROFILE_PRICE_MODES = {"press", "painted"}


SOURCE_MODEL_MAP = {
    "profile": Profile,
    "glass_type": GlassType,
    "other_material": OtherMaterial,
    "remote": Remote,
}


def _product_query():
    return (selectinload(Product.variants),)


def _normalize_optional_text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _get_active_product(db: Session, product_id: UUID) -> Product | None:
    return (
        db.query(Product)
        .options(*_product_query())
        .filter(
            Product.id == product_id,
            Product.is_deleted == False,  # noqa: E712
            Product.source_type.isnot(None),
            Product.source_id.isnot(None),
        )
        .first()
    )


def _ensure_generic_source_exists(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
):
    model = SOURCE_MODEL_MAP.get(str(source_type))
    if model is None:
        raise ValueError("Unsupported source_type")
    row = (
        db.query(model)
        .filter(
            model.id == source_id,
            model.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if row is None:
        raise ValueError(f"{source_type} source not found")
    return row


def _resolve_other_material_variant(
    db: Session,
    *,
    source_id: UUID,
    source_variant_id: UUID | None,
) -> OtherMaterialVariant | None:
    if source_variant_id is None:
        return None
    row = (
        db.query(OtherMaterialVariant)
        .filter(
            OtherMaterialVariant.id == source_variant_id,
            OtherMaterialVariant.material_id == source_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .first()
    )
    if row is None:
        raise ValueError("other_material variant not found")
    return row


def _resolve_profile_length_variant(
    db: Session,
    *,
    source_id: UUID,
    source_variant_id: UUID | None,
) -> ProfileLength:
    if source_variant_id is None:
        raise ValueError("source_variant_id is required for source_type='profile'")
    row = (
        db.query(ProfileLength)
        .filter(
            ProfileLength.id == source_variant_id,
            ProfileLength.profile_id == source_id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .first()
    )
    if row is None:
        raise ValueError("profile length variant not found")
    return row


def _normalize_source_binding(
    db: Session,
    *,
    source_type: str | None,
    source_id: UUID | None,
    source_variant_id: UUID | None = None,
) -> tuple[str, UUID, UUID | None]:
    normalized_source_type = str(source_type or "").strip()
    normalized_source_id = source_id
    if not normalized_source_type or normalized_source_id is None:
        raise ValueError("source_type and source_id are required")

    source_row = _ensure_generic_source_exists(
        db,
        source_type=normalized_source_type,
        source_id=normalized_source_id,
    )

    normalized_source_variant_id = source_variant_id
    if normalized_source_type == "profile":
        _resolve_profile_length_variant(
            db,
            source_id=normalized_source_id,
            source_variant_id=normalized_source_variant_id,
        )
    elif normalized_source_type == "other_material":
        _resolve_other_material_variant(
            db,
            source_id=normalized_source_id,
            source_variant_id=normalized_source_variant_id,
        )
        # If material is not variant-enabled, reject accidental variant binding.
        mode = resolve_other_material_mode(source_row)
        if not mode.varyantli and normalized_source_variant_id is not None:
            raise ValueError("source_variant_id cannot be used for non-variant other_material")
    elif normalized_source_variant_id is not None:
        raise ValueError("source_variant_id can only be used with source_type='profile' or 'other_material'")

    return normalized_source_type, normalized_source_id, normalized_source_variant_id


def _normalize_price_mode(
    *,
    source_type: str,
    source_variant_id: UUID | None,
    price_mode: str | None,
) -> str:
    normalized = str(price_mode or DEFAULT_PRICE_MODE).strip().lower() or DEFAULT_PRICE_MODE
    if source_type == "profile":
        if source_variant_id is None:
            # Legacy compatibility: some internal flows still publish profile
            # products without explicit length/mode linkage.
            return DEFAULT_PRICE_MODE
        if normalized == DEFAULT_PRICE_MODE:
            return "press"
        if normalized not in PROFILE_PRICE_MODES:
            raise ValueError("price_mode must be 'press' or 'painted' for source_type='profile'")
        return normalized
    if normalized != DEFAULT_PRICE_MODE:
        raise ValueError("price_mode can only be 'press' or 'painted' for source_type='profile'")
    return DEFAULT_PRICE_MODE


def hydrate_product_for_output(
    db: Session,
    product: Product | None,
) -> Product | None:
    if product is None:
        return None
    price_mode = str(getattr(product, "price_mode", DEFAULT_PRICE_MODE) or DEFAULT_PRICE_MODE)
    is_painted = price_mode == "painted"
    final_unit_price = resolve_product_source_base_price(
        db,
        product=product,
        is_painted=is_painted,
        fallback_zero=True,
    )
    setattr(
        product,
        "final_unit_price",
        final_unit_price,
    )
    # Backward-compatible alias for legacy UI/read models.
    setattr(product, "resolved_price", final_unit_price)
    return product


def hydrate_products_for_output(db: Session, products: list[Product]) -> list[Product]:
    for product in products:
        hydrate_product_for_output(db, product)
    return products


def get_product_by_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    price_mode: str | None = None,
) -> Product | None:
    query = (
        db.query(Product)
        .options(*_product_query())
        .filter(
            Product.source_type == source_type,
            Product.source_id == source_id,
            Product.is_deleted == False,  # noqa: E712
        )
    )
    if source_variant_id is None:
        query = query.filter(Product.source_variant_id == None)  # noqa: E712
    else:
        query = query.filter(Product.source_variant_id == source_variant_id)
    normalized_price_mode = str(price_mode or DEFAULT_PRICE_MODE).strip().lower() or DEFAULT_PRICE_MODE
    query = query.filter(Product.price_mode == normalized_price_mode)
    row = query.first()
    return hydrate_product_for_output(db, row)


def _list_products_by_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    filter_by_source_variant: bool = False,
    price_mode: str | None = None,
    include_deleted: bool = False,
) -> list[Product]:
    query = (
        db.query(Product)
        .options(*_product_query())
        .filter(
            Product.source_type == source_type,
            Product.source_id == source_id,
        )
    )
    if filter_by_source_variant:
        if source_variant_id is None:
            query = query.filter(Product.source_variant_id == None)  # noqa: E712
        else:
            query = query.filter(Product.source_variant_id == source_variant_id)
    if price_mode is not None:
        normalized_price_mode = str(price_mode or DEFAULT_PRICE_MODE).strip().lower() or DEFAULT_PRICE_MODE
        query = query.filter(Product.price_mode == normalized_price_mode)
    if not include_deleted:
        query = query.filter(Product.is_deleted == False)  # noqa: E712
    return query.order_by(Product.sort_index.asc(), Product.created_at.asc()).all()


def _product_unit_from_birim(value: str | None) -> str:
    mapping = {
        "ADET": "adet",
        "M": "m",
        "M2": "m2",
        "KG": "kg",
    }
    return mapping.get(str(value or "ADET").strip().upper(), "adet")


def _material_variant_display_suffix(
    db: Session,
    *,
    source_id: UUID,
    source_variant_id: UUID | None,
) -> str | None:
    variant = _resolve_other_material_variant(
        db,
        source_id=source_id,
        source_variant_id=source_variant_id,
    )
    if variant is None:
        return None
    if variant.label not in (None, ""):
        return str(variant.label)
    return f"{int(variant.length_mm)} mm"


def _profile_variant_display_suffix(
    db: Session,
    *,
    source_id: UUID,
    source_variant_id: UUID | None,
) -> str | None:
    variant = _resolve_profile_length_variant(
        db,
        source_id=source_id,
        source_variant_id=source_variant_id,
    )
    return f"{int(variant.length_mm)} mm"


def _component_defaults_for_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    price_mode: str = DEFAULT_PRICE_MODE,
) -> dict[str, str]:
    if source_type == "profile":
        row = db.query(Profile).filter(Profile.id == source_id, Profile.is_deleted == False).first()  # noqa: E712
        if row is None:
            raise ValueError("profile source not found")
        suffix = _profile_variant_display_suffix(
            db,
            source_id=source_id,
            source_variant_id=source_variant_id,
        )
        name = str(row.profil_isim)
        if suffix:
            name = f"{name} / {suffix}"
        if price_mode == "press":
            name = f"{name} / Pres"
        elif price_mode == "painted":
            name = f"{name} / Boyali"
        return {
            "name": name,
            "pricing_type": "olculu",
            "unit": "kg",
            "category": "profile",
        }

    if source_type == "glass_type":
        row = db.query(GlassType).filter(GlassType.id == source_id, GlassType.is_deleted == False).first()  # noqa: E712
        if row is None:
            raise ValueError("glass_type source not found")
        return {
            "name": str(row.cam_isim),
            "pricing_type": "olculu",
            "unit": "m2",
            "category": "glass_type",
        }

    if source_type == "other_material":
        row = (
            db.query(OtherMaterial)
            .filter(OtherMaterial.id == source_id, OtherMaterial.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is None:
            raise ValueError("other_material source not found")
        satis_turu = str(getattr(row, "satis_turu", "") or "").strip().lower()
        pricing_type = "olculu" if satis_turu == "olcu" else "adetli"
        suffix = _material_variant_display_suffix(
            db,
            source_id=source_id,
            source_variant_id=source_variant_id,
        )
        name = str(row.diger_malzeme_isim)
        if suffix:
            name = f"{name} / {suffix}"
        return {
            "name": name,
            "pricing_type": pricing_type,
            "unit": _product_unit_from_birim(getattr(row, "birim", None)),
            "category": "other_material",
        }

    if source_type == "remote":
        row = db.query(Remote).filter(Remote.id == source_id, Remote.is_deleted == False).first()  # noqa: E712
        if row is None:
            raise ValueError("remote source not found")
        return {
            "name": str(row.kumanda_isim),
            "pricing_type": "adetli",
            "unit": "adet",
            "category": "remote",
        }

    raise ValueError("Unsupported source_type")


def _product_unit_to_inventory_uom(unit: str | None) -> str:
    mapping = {"adet": "ADET", "m": "M", "m2": "M2", "kg": "KG"}
    return mapping.get(str(unit or "adet").strip().lower(), "ADET")


def _get_inventory_item(db: Session, inventory_item_id: UUID | None) -> InventoryItem | None:
    if inventory_item_id is None:
        return None
    return db.query(InventoryItem).filter(InventoryItem.id == inventory_item_id).first()


def _ensure_inventory_item_compatible(
    db: Session,
    *,
    inventory_item_id: UUID | None,
    expected_uom: str,
    expected_product_item_id: UUID | None = None,
) -> None:
    item = _get_inventory_item(db, inventory_item_id)
    if item is None:
        if inventory_item_id is None:
            return
        raise ValueError("Inventory item not found")

    if str(item.item_type) not in {"product", "other_material"}:
        raise ValueError("Inventory item must be product or other_material for product variants")
    if str(item.base_uom) != expected_uom:
        raise ValueError(f"Inventory item base_uom must be {expected_uom}")
    if (
        expected_product_item_id is not None
        and str(item.item_type) == "product"
        and item.item_id != expected_product_item_id
    ):
        raise ValueError("Product inventory item must belong to the same product variant")


def _create_product_inventory_item(
    db: Session,
    *,
    item_id: UUID,
    base_uom: str,
) -> InventoryItem:
    existing = (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == "product",
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == None,  # noqa: E712
        )
        .first()
    )
    if existing is not None:
        return existing

    savepoint = db.begin_nested()
    try:
        row = InventoryItem(
            item_type="product",
            item_id=item_id,
            variant_key=None,
            base_uom=base_uom,
            factor_to_base=1,
            current_qty_base=0,
            min_qty_base=0,
            is_active=True,
        )
        db.add(row)
        db.flush()
        savepoint.commit()
        return row
    except IntegrityError:
        savepoint.rollback()

    existing = (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == "product",
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == None,  # noqa: E712
        )
        .first()
    )
    if existing is None:
        raise RuntimeError("Failed to create product inventory item")
    return existing


def _ensure_variant_sku_available(
    db: Session,
    *,
    sku: str | None,
    exclude_variant_id: UUID | None = None,
) -> None:
    if not sku:
        return
    query = db.query(ProductVariant.id).filter(ProductVariant.sku == sku)
    if exclude_variant_id is not None:
        query = query.filter(ProductVariant.id != exclude_variant_id)
    if query.first() is not None:
        raise ValueError("SKU already exists")


def get_products_page(
    db: Session,
    *,
    page: int = 1,
    limit: int = 50,
    search: str | None = None,
    source_type: str | None = None,
    source_id: UUID | None = None,
    source_variant_id: UUID | None = None,
    price_mode: str | None = None,
    is_active: Optional[bool] = None,
) -> tuple[list[Product], int]:
    query = (
        db.query(Product)
        .options(*_product_query())
        .filter(
            Product.is_deleted == False,  # noqa: E712
            Product.source_type.isnot(None),
            Product.source_id.isnot(None),
        )
    )

    if search:
        like = f"%{search.strip().lower()}%"
        query = query.filter(func.lower(Product.name).like(like))
    if source_type:
        query = query.filter(Product.source_type == source_type.strip())
    if source_id is not None:
        query = query.filter(Product.source_id == source_id)
    if source_variant_id is not None:
        query = query.filter(Product.source_variant_id == source_variant_id)
    if price_mode is not None:
        query = query.filter(Product.price_mode == str(price_mode).strip().lower())
    if is_active is not None:
        query = query.filter(Product.is_active == bool(is_active))

    total = query.order_by(None).count()
    items = (
        query.order_by(Product.sort_index.asc(), Product.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return hydrate_products_for_output(db, items), total


def get_product(db: Session, product_id: UUID) -> Product | None:
    return hydrate_product_for_output(db, _get_active_product(db, product_id))


def create_product(db: Session, data: ProductCreate) -> Product:
    source_type, source_id, source_variant_id = _normalize_source_binding(
        db,
        source_type=data.source_type,
        source_id=data.source_id,
        source_variant_id=data.source_variant_id,
    )
    price_mode = _normalize_price_mode(
        source_type=source_type,
        source_variant_id=source_variant_id,
        price_mode=data.price_mode,
    )
    component_defaults = _component_defaults_for_source(
        db,
        source_type=source_type,
        source_id=source_id,
        source_variant_id=source_variant_id,
        price_mode=price_mode,
    )

    existing = get_product_by_source(
        db,
        source_type=source_type,
        source_id=source_id,
        source_variant_id=source_variant_id,
        price_mode=price_mode,
    )
    if existing is not None:
        raise ValueError("Product already exists")

    row = Product(
        # legacy columns still populated for compatibility.
        name=component_defaults["name"],
        product_type="component",
        pricing_type=component_defaults["pricing_type"],
        sales_type="standart",
        base_price=None,
        unit=component_defaults["unit"],
        category=component_defaults["category"],
        description=_normalize_optional_text(data.description),
        photo_url=_normalize_optional_text(data.photo_url),
        source_type=source_type,
        source_id=source_id,
        source_variant_id=source_variant_id,
        price_mode=price_mode,
        is_marketplace_visible=bool(data.is_marketplace_visible),
        sort_index=int(data.sort_index),
        is_active=True,
        is_deleted=False,
    )
    db.add(row)
    db.flush()
    return hydrate_product_for_output(db, _get_active_product(db, row.id) or row)


def update_product(db: Session, product_id: UUID, data: ProductUpdate) -> Product | None:
    row = _get_active_product(db, product_id)
    if row is None:
        return None

    payload = data.dict(exclude_unset=True)
    if "description" in payload:
        row.description = _normalize_optional_text(payload["description"])
    if "photo_url" in payload:
        row.photo_url = _normalize_optional_text(payload["photo_url"])
    if "is_marketplace_visible" in payload and payload["is_marketplace_visible"] is not None:
        row.is_marketplace_visible = bool(payload["is_marketplace_visible"])
    if "sort_index" in payload and payload["sort_index"] is not None:
        row.sort_index = int(payload["sort_index"])
    if "is_active" in payload and payload["is_active"] is not None:
        row.is_active = bool(payload["is_active"])
        if row.is_active is False:
            for variant in row.variants:
                variant.is_active = False

    db.add(row)
    db.flush()
    return hydrate_product_for_output(db, _get_active_product(db, row.id))


def delete_product(db: Session, product_id: UUID) -> bool:
    row = _get_active_product(db, product_id)
    if row is None:
        return False

    row.is_deleted = True
    row.is_active = False
    for variant in row.variants:
        variant.is_active = False
        db.add(variant)
    db.add(row)
    db.flush()
    return True


def get_product_variants(db: Session, product_id: UUID) -> list[ProductVariant] | None:
    product = _get_active_product(db, product_id)
    if product is None:
        return None
    return list(product.variants)


def publish_component_product(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    price_mode: str | None = None,
    name: str | None = None,
    description: str | None = None,
    photo_url: str | None = None,
) -> Product:
    normalized_source_type, normalized_source_id, normalized_source_variant_id = _normalize_source_binding(
        db,
        source_type=source_type,
        source_id=source_id,
        source_variant_id=source_variant_id,
    )
    normalized_price_mode = _normalize_price_mode(
        source_type=normalized_source_type,
        source_variant_id=normalized_source_variant_id,
        price_mode=price_mode,
    )
    defaults = _component_defaults_for_source(
        db,
        source_type=normalized_source_type,
        source_id=normalized_source_id,
        source_variant_id=normalized_source_variant_id,
        price_mode=normalized_price_mode,
    )
    existing = get_product_by_source(
        db,
        source_type=normalized_source_type,
        source_id=normalized_source_id,
        source_variant_id=normalized_source_variant_id,
        price_mode=normalized_price_mode,
    )
    if existing is not None:
        existing.product_type = "component"
        existing.source_type = normalized_source_type
        existing.source_id = normalized_source_id
        existing.source_variant_id = normalized_source_variant_id
        existing.price_mode = normalized_price_mode
        existing.is_marketplace_visible = True
        existing.is_active = True
        existing.sales_type = "standart"
        existing.pricing_type = defaults["pricing_type"]
        existing.unit = defaults["unit"]
        existing.category = defaults["category"]
        existing.base_price = None
        existing.name = defaults["name"]
        if description is not None:
            existing.description = _normalize_optional_text(description)
        if photo_url is not None:
            existing.photo_url = _normalize_optional_text(photo_url)
        db.add(existing)
        db.flush()
        return hydrate_product_for_output(db, existing) or existing

    row = Product(
        name=defaults["name"],
        description=_normalize_optional_text(description),
        photo_url=_normalize_optional_text(photo_url),
        product_type="component",
        source_type=normalized_source_type,
        source_id=normalized_source_id,
        source_variant_id=normalized_source_variant_id,
        price_mode=normalized_price_mode,
        pricing_type=defaults["pricing_type"],
        sales_type="standart",
        base_price=None,
        unit=defaults["unit"],
        is_marketplace_visible=True,
        category=defaults["category"],
        sort_index=0,
        is_active=True,
        is_deleted=False,
    )
    db.add(row)
    db.flush()
    return hydrate_product_for_output(db, _get_active_product(db, row.id) or row)


def publish_component_products_for_other_material(
    db: Session,
    *,
    source_id: UUID,
    description: str | None = None,
    photo_url: str | None = None,
) -> list[Product]:
    material = (
        db.query(OtherMaterial)
        .filter(
            OtherMaterial.id == source_id,
            OtherMaterial.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if material is None:
        raise ValueError("other_material source not found")

    rows = (
        db.query(OtherMaterialVariant)
        .filter(
            OtherMaterialVariant.material_id == source_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .order_by(OtherMaterialVariant.length_mm.asc(), OtherMaterialVariant.created_at.asc())
        .all()
    )
    if not rows:
        return [
            publish_component_product(
                db,
                source_type="other_material",
                source_id=source_id,
                source_variant_id=None,
                description=description,
                photo_url=photo_url,
            )
        ]

    out: list[Product] = []
    for row in rows:
        out.append(
            publish_component_product(
                db,
                source_type="other_material",
                source_id=source_id,
                source_variant_id=row.id,
                description=description,
                photo_url=photo_url,
            )
        )
    return out


def publish_component_products_for_profile(
    db: Session,
    *,
    source_id: UUID,
    description: str | None = None,
    photo_url: str | None = None,
) -> list[Product]:
    profile = (
        db.query(Profile)
        .filter(
            Profile.id == source_id,
            Profile.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if profile is None:
        raise ValueError("profile source not found")

    rows = (
        db.query(ProfileLength)
        .filter(
            ProfileLength.profile_id == source_id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .order_by(ProfileLength.length_mm.asc(), ProfileLength.created_at.asc())
        .all()
    )
    if not rows:
        raise ValueError("profile length variant not found")

    out: list[Product] = []
    for row in rows:
        out.append(
            publish_component_product(
                db,
                source_type="profile",
                source_id=source_id,
                source_variant_id=row.id,
                price_mode="press",
                description=description,
                photo_url=photo_url,
            )
        )
        out.append(
            publish_component_product(
                db,
                source_type="profile",
                source_id=source_id,
                source_variant_id=row.id,
                price_mode="painted",
                description=description,
                photo_url=photo_url,
            )
        )
    return out


def update_product_settings_by_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    price_mode: str | None = None,
    name: str | None = None,
    description: str | None = None,
    photo_url: str | None = None,
    is_marketplace_visible: bool | None = None,
) -> Product:
    target_rows: list[Product]
    if source_variant_id is None:
        target_rows = _list_products_by_source(
            db,
            source_type=source_type,
            source_id=source_id,
            source_variant_id=None,
            price_mode=price_mode,
            include_deleted=False,
        )
    else:
        if price_mode is None:
            target_rows = _list_products_by_source(
                db,
                source_type=source_type,
                source_id=source_id,
                source_variant_id=source_variant_id,
                filter_by_source_variant=True,
                include_deleted=False,
            )
        else:
            row = get_product_by_source(
                db,
                source_type=source_type,
                source_id=source_id,
                source_variant_id=source_variant_id,
                price_mode=price_mode,
            )
            target_rows = [row] if row is not None else []

    if not target_rows:
        raise ValueError("Product not found")

    for row in target_rows:
        if description is not None:
            row.description = _normalize_optional_text(description)
        if photo_url is not None:
            row.photo_url = _normalize_optional_text(photo_url)
        if is_marketplace_visible is not None:
            row.is_marketplace_visible = bool(is_marketplace_visible)
        db.add(row)
    db.flush()
    return hydrate_product_for_output(db, target_rows[0]) or target_rows[0]


def unpublish_product_by_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
    source_variant_id: UUID | None = None,
    price_mode: str | None = None,
) -> Product:
    target_rows: list[Product]
    if source_variant_id is None:
        target_rows = _list_products_by_source(
            db,
            source_type=source_type,
            source_id=source_id,
            source_variant_id=None,
            price_mode=price_mode,
            include_deleted=False,
        )
    else:
        if price_mode is None:
            target_rows = _list_products_by_source(
                db,
                source_type=source_type,
                source_id=source_id,
                source_variant_id=source_variant_id,
                filter_by_source_variant=True,
                include_deleted=False,
            )
        else:
            row = get_product_by_source(
                db,
                source_type=source_type,
                source_id=source_id,
                source_variant_id=source_variant_id,
                price_mode=price_mode,
            )
            target_rows = [row] if row is not None else []

    if not target_rows:
        raise ValueError("Product not found")
    for row in target_rows:
        row.is_marketplace_visible = False
        db.add(row)
    db.flush()
    return hydrate_product_for_output(db, target_rows[0]) or target_rows[0]


def create_product_variant(db: Session, product_id: UUID, data: ProductVariantCreate) -> ProductVariant:
    product = _get_active_product(db, product_id)
    if product is None:
        raise ValueError("Product not found")
    if product.sales_type != "varyantli":
        raise ValueError("Variants can only be added to variant products")
    if data.create_stock_card and data.inventory_item_id is not None:
        raise ValueError("create_stock_card cannot be used together with inventory_item_id")

    normalized_sku = _normalize_optional_text(data.sku)
    _ensure_variant_sku_available(db, sku=normalized_sku)
    _ensure_inventory_item_compatible(
        db,
        inventory_item_id=data.inventory_item_id,
        expected_uom=_product_unit_to_inventory_uom(product.unit),
    )

    row = ProductVariant(
        product_id=product.id,
        label=data.label.strip(),
        sku=normalized_sku,
        price_override=data.price_override,
        weight=data.weight,
        attributes=data.attributes or {},
        inventory_item_id=data.inventory_item_id,
        is_marketplace_visible=bool(data.is_marketplace_visible),
        sort_index=int(data.sort_index),
        is_active=True,
    )
    db.add(row)
    db.flush()

    if data.create_stock_card and row.inventory_item_id is None:
        inventory_item = _create_product_inventory_item(
            db,
            item_id=row.id,
            base_uom=_product_unit_to_inventory_uom(product.unit),
        )
        row.inventory_item_id = inventory_item.id
        db.add(row)
        db.flush()

    return row


def update_product_variant(
    db: Session,
    product_id: UUID,
    variant_id: UUID,
    data: ProductVariantUpdate,
) -> ProductVariant | None:
    product = _get_active_product(db, product_id)
    if product is None:
        return None

    row = (
        db.query(ProductVariant)
        .filter(
            ProductVariant.id == variant_id,
            ProductVariant.product_id == product_id,
        )
        .first()
    )
    if row is None:
        return None

    payload = data.dict(exclude_unset=True)
    create_stock_card = bool(payload.pop("create_stock_card", False))
    if create_stock_card and payload.get("inventory_item_id") not in (None, row.inventory_item_id):
        raise ValueError("create_stock_card cannot be used together with inventory_item_id")
    if "inventory_item_id" in payload:
        _ensure_inventory_item_compatible(
            db,
            inventory_item_id=payload["inventory_item_id"],
            expected_uom=_product_unit_to_inventory_uom(product.unit),
            expected_product_item_id=row.id,
        )

    normalized_sku = _normalize_optional_text(payload.get("sku")) if "sku" in payload else row.sku
    _ensure_variant_sku_available(db, sku=normalized_sku, exclude_variant_id=row.id)

    if "label" in payload and payload["label"] is not None:
        row.label = payload["label"].strip()
    if "sku" in payload:
        row.sku = normalized_sku
    if "price_override" in payload:
        row.price_override = payload["price_override"]
    if "weight" in payload:
        row.weight = payload["weight"]
    if "attributes" in payload and payload["attributes"] is not None:
        row.attributes = payload["attributes"]
    if "inventory_item_id" in payload:
        row.inventory_item_id = payload["inventory_item_id"]
    if "is_marketplace_visible" in payload and payload["is_marketplace_visible"] is not None:
        row.is_marketplace_visible = bool(payload["is_marketplace_visible"])
    if "sort_index" in payload and payload["sort_index"] is not None:
        row.sort_index = int(payload["sort_index"])
    if "is_active" in payload and payload["is_active"] is not None:
        row.is_active = bool(payload["is_active"])

    if create_stock_card and row.inventory_item_id is None:
        inventory_item = _create_product_inventory_item(
            db,
            item_id=row.id,
            base_uom=_product_unit_to_inventory_uom(product.unit),
        )
        row.inventory_item_id = inventory_item.id

    db.add(row)
    db.flush()
    return row


def delete_product_variant(db: Session, product_id: UUID, variant_id: UUID) -> bool:
    product = _get_active_product(db, product_id)
    if product is None:
        return False

    row = (
        db.query(ProductVariant)
        .filter(
            ProductVariant.id == variant_id,
            ProductVariant.product_id == product_id,
        )
        .first()
    )
    if row is None:
        return False

    row.is_active = False
    db.add(row)
    db.flush()
    return True
