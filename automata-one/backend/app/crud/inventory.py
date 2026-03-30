from __future__ import annotations

from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy import String, and_, case, cast, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.glass_type import GlassType
from app.models.inventory import InventoryItem, InventoryMovement, CartInventoryTx
from app.models.inventory_config import InventoryConfig
from app.models.other_material import OtherMaterial
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.remote import Remote


def get_items_page(
    db: Session,
    *,
    item_type: Optional[str] = None,
    q: Optional[str] = None,
    sort_by: Optional[str] = None,
    sort_dir: str = "desc",
    status_in: Optional[list[str]] = None,
    below_min_only: bool = False,
    current_qty_gte: Optional[float] = None,
    current_qty_lte: Optional[float] = None,
    min_qty_gte: Optional[float] = None,
    min_qty_lte: Optional[float] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[InventoryItem], int]:
    base_q = db.query(InventoryItem)
    gap_expr = InventoryItem.current_qty_base - InventoryItem.min_qty_base
    status_rank_expr = case(
        (InventoryItem.current_qty_base < 0, 0),
        (InventoryItem.current_qty_base == 0, 1),
        (InventoryItem.current_qty_base <= InventoryItem.min_qty_base, 2),
        else_=3,
    )

    if item_type is not None:
        base_q = base_q.filter(InventoryItem.item_type == item_type)

    catalog_profile_ids = (
        db.query(Profile.id)
        .filter(Profile.is_deleted == False)  # noqa: E712
        .subquery()
    )
    catalog_glass_ids = (
        db.query(GlassType.id)
        .filter(GlassType.is_deleted == False)  # noqa: E712
        .subquery()
    )
    catalog_remote_ids = (
        db.query(Remote.id)
        .filter(Remote.is_deleted == False)  # noqa: E712
        .subquery()
    )
    catalog_material_ids = (
        db.query(OtherMaterial.id)
        .filter(OtherMaterial.is_deleted == False)  # noqa: E712
        .subquery()
    )
    catalog_product_ids = (
        db.query(Product.id)
        .filter(Product.is_deleted == False)  # noqa: E712
        .subquery()
    )
    catalog_product_variant_ids = (
        db.query(ProductVariant.id)
        .join(Product, Product.id == ProductVariant.product_id)
        .filter(Product.is_deleted == False)  # noqa: E712
        .subquery()
    )
    base_q = base_q.filter(
        or_(
            and_(
                InventoryItem.item_type == "profile",
                InventoryItem.item_id.in_(select(catalog_profile_ids.c.id)),
            ),
            and_(
                InventoryItem.item_type == "glass",
                InventoryItem.item_id.in_(select(catalog_glass_ids.c.id)),
            ),
            and_(
                InventoryItem.item_type == "remote",
                InventoryItem.item_id.in_(select(catalog_remote_ids.c.id)),
            ),
            and_(
                InventoryItem.item_type == "other_material",
                InventoryItem.item_id.in_(select(catalog_material_ids.c.id)),
            ),
            and_(
                InventoryItem.item_type == "product",
                or_(
                    InventoryItem.item_id.in_(select(catalog_product_ids.c.id)),
                    InventoryItem.item_id.in_(select(catalog_product_variant_ids.c.id)),
                ),
            ),
        )
    )

    if q:
        like = f"%{q}%"

        search_profile_ids = (
            db.query(Profile.id)
            .filter(
                Profile.is_deleted == False,  # noqa: E712
                or_(Profile.profil_kodu.ilike(like), Profile.profil_isim.ilike(like)),
            )
            .subquery()
        )
        search_glass_ids = (
            db.query(GlassType.id)
            .filter(
                GlassType.is_deleted == False,  # noqa: E712
                GlassType.cam_isim.ilike(like),
            )
            .subquery()
        )
        search_remote_ids = (
            db.query(Remote.id)
            .filter(
                Remote.is_deleted == False,  # noqa: E712
                Remote.kumanda_isim.ilike(like),
            )
            .subquery()
        )
        search_material_ids = (
            db.query(OtherMaterial.id)
            .filter(
                OtherMaterial.is_deleted == False,  # noqa: E712
                OtherMaterial.diger_malzeme_isim.ilike(like),
            )
            .subquery()
        )
        search_product_ids = (
            db.query(Product.id)
            .filter(
                Product.is_deleted == False,  # noqa: E712
                Product.name.ilike(like),
            )
            .subquery()
        )
        search_product_variant_ids = (
            db.query(ProductVariant.id)
            .join(Product, Product.id == ProductVariant.product_id)
            .filter(
                Product.is_deleted == False,  # noqa: E712
                or_(
                    Product.name.ilike(like),
                    ProductVariant.label.ilike(like),
                    ProductVariant.sku.ilike(like),
                ),
            )
            .subquery()
        )

        base_q = base_q.filter(
            or_(
                cast(InventoryItem.item_id, String).ilike(like),
                and_(
                    InventoryItem.item_type == "profile",
                    InventoryItem.item_id.in_(select(search_profile_ids.c.id)),
                ),
                and_(
                    InventoryItem.item_type == "glass",
                    InventoryItem.item_id.in_(select(search_glass_ids.c.id)),
                ),
                and_(
                    InventoryItem.item_type == "remote",
                    InventoryItem.item_id.in_(select(search_remote_ids.c.id)),
                ),
                and_(
                    InventoryItem.item_type == "other_material",
                    InventoryItem.item_id.in_(select(search_material_ids.c.id)),
                ),
                and_(
                    InventoryItem.item_type == "product",
                    or_(
                        InventoryItem.item_id.in_(select(search_product_ids.c.id)),
                        InventoryItem.item_id.in_(select(search_product_variant_ids.c.id)),
                    ),
                ),
            )
        )

    if current_qty_gte is not None:
        base_q = base_q.filter(InventoryItem.current_qty_base >= current_qty_gte)
    if current_qty_lte is not None:
        base_q = base_q.filter(InventoryItem.current_qty_base <= current_qty_lte)
    if min_qty_gte is not None:
        base_q = base_q.filter(InventoryItem.min_qty_base >= min_qty_gte)
    if min_qty_lte is not None:
        base_q = base_q.filter(InventoryItem.min_qty_base <= min_qty_lte)

    if below_min_only:
        base_q = base_q.filter(InventoryItem.current_qty_base <= InventoryItem.min_qty_base)

    if status_in:
        status_filters = []
        if "negative" in status_in:
            status_filters.append(InventoryItem.current_qty_base < 0)
        if "out_of_stock" in status_in:
            status_filters.append(InventoryItem.current_qty_base == 0)
        if "low_stock" in status_in:
            status_filters.append(
                and_(
                    InventoryItem.current_qty_base > 0,
                    InventoryItem.current_qty_base <= InventoryItem.min_qty_base,
                )
            )
        if "ok" in status_in:
            status_filters.append(InventoryItem.current_qty_base > InventoryItem.min_qty_base)
        if status_filters:
            base_q = base_q.filter(or_(*status_filters))

    total = base_q.order_by(None).count()

    if sort_by is None:
        order_by_clauses = [InventoryItem.created_at.desc()]
    else:
        if sort_by == "stock_status":
            sort_expr = status_rank_expr
        elif sort_by == "gap_to_min":
            sort_expr = gap_expr
        elif sort_by == "updated_at":
            sort_expr = InventoryItem.updated_at
        elif sort_by == "current_qty_base":
            sort_expr = InventoryItem.current_qty_base
        elif sort_by == "min_qty_base":
            sort_expr = InventoryItem.min_qty_base
        else:
            sort_expr = InventoryItem.created_at

        if sort_dir == "asc":
            order_by_clauses = [sort_expr.asc(), InventoryItem.created_at.desc()]
        else:
            order_by_clauses = [sort_expr.desc(), InventoryItem.created_at.desc()]

    items = (
        base_q.order_by(*order_by_clauses)
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


def get_item_by_id(
    db: Session,
    *,
    inventory_item_id: UUID,
) -> Optional[InventoryItem]:
    return db.query(InventoryItem).filter(InventoryItem.id == inventory_item_id).first()


def get_item_by_identity(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    variant_key: Optional[str],
) -> Optional[InventoryItem]:
    return (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == variant_key,
        )
        .first()
    )


def get_movements_page(
    db: Session,
    *,
    cart_id: Optional[UUID] = None,
    inventory_item_id: Optional[UUID] = None,
    item_type: Optional[str] = None,
    movement_type: Optional[str] = None,
    movement_group: Optional[str] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[InventoryMovement], int]:
    base_q = db.query(InventoryMovement)
    if cart_id is not None:
        base_q = base_q.filter(InventoryMovement.cart_id == cart_id)
    if inventory_item_id is not None:
        base_q = base_q.filter(InventoryMovement.inventory_item_id == inventory_item_id)
    if movement_type is not None:
        base_q = base_q.filter(InventoryMovement.movement_type == movement_type)
    if movement_group is not None:
        normalized_group = movement_group.strip().lower()
        if normalized_group == "incoming":
            base_q = base_q.filter(
                or_(
                    InventoryMovement.movement_type.in_(("IN", "RELEASE")),
                    and_(
                        InventoryMovement.movement_type == "ADJUST",
                        InventoryMovement.qty_delta_base > 0,
                    ),
                )
            )
        elif normalized_group == "outgoing":
            base_q = base_q.filter(
                or_(
                    InventoryMovement.movement_type.in_(("OUT", "RESERVE")),
                    and_(
                        InventoryMovement.movement_type == "ADJUST",
                        InventoryMovement.qty_delta_base < 0,
                    ),
                )
            )
        elif normalized_group == "neutral":
            base_q = base_q.filter(
                InventoryMovement.movement_type == "ADJUST",
                InventoryMovement.qty_delta_base == 0,
            )
        else:
            raise ValueError("Invalid movement_group. Allowed: incoming, outgoing, neutral")
    if date_from is not None:
        base_q = base_q.filter(InventoryMovement.created_at >= date_from)
    if date_to is not None:
        base_q = base_q.filter(InventoryMovement.created_at <= date_to)
    if item_type is not None:
        base_q = base_q.join(InventoryItem, InventoryMovement.inventory_item_id == InventoryItem.id).filter(
            InventoryItem.item_type == item_type
        )

    total = base_q.order_by(None).count()
    items = (
        base_q.order_by(InventoryMovement.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


def get_project_tx(
    db: Session,
    *,
    cart_id: UUID,
    tenant_id: Optional[UUID] = None,
    for_update: bool = False,
) -> Optional[CartInventoryTx]:
    q = db.query(CartInventoryTx).filter(CartInventoryTx.cart_id == cart_id)
    if tenant_id is not None:
        q = q.filter(CartInventoryTx.tenant_id == tenant_id)
    if for_update:
        q = q.with_for_update()
    return q.first()


def get_inventory_config(db: Session) -> Optional[InventoryConfig]:
    return (
        db.query(InventoryConfig)
        .filter(InventoryConfig.singleton_key == True)  # noqa: E712
        .first()
    )


def upsert_inventory_config(db: Session, *, mode: str) -> InventoryConfig:
    cfg = get_inventory_config(db)
    if cfg is not None:
        cfg.stock_deduction_mode = mode
        db.commit()
        db.refresh(cfg)
        return cfg

    savepoint = db.begin_nested()
    try:
        cfg = InventoryConfig(singleton_key=True, stock_deduction_mode=mode)
        db.add(cfg)
        db.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        cfg = get_inventory_config(db)

    if cfg is None:
        raise RuntimeError("Failed to create inventory config")

    cfg.stock_deduction_mode = mode
    db.commit()
    db.refresh(cfg)
    return cfg
