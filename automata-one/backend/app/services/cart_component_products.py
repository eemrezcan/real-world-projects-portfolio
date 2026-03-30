from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, selectinload

from app.models.product import Product
from app.models.cart import Cart
from app.models.cart_product import CartProduct


COMPONENT_SOURCE_TYPES = ("profile", "glass_type", "other_material", "remote")
SOURCE_TYPE_TO_EXTRA_ITEM_TYPE = {
    "profile": "extra_profile",
    "glass_type": "extra_glass",
    "other_material": "extra_material",
    "remote": "extra_remote",
}
EXTRA_ITEM_TYPE_TO_SOURCE_TYPE = {
    value: key
    for key, value in SOURCE_TYPE_TO_EXTRA_ITEM_TYPE.items()
}

def component_project_product_query(
    db: Session,
    *,
    cart_id: UUID | None = None,
    include_inactive: bool = True,
    source_type: str | None = None,
    source_ids: list[UUID] | None = None,
):
    query = (
        db.query(CartProduct)
        .options(
            selectinload(CartProduct.product),
            selectinload(CartProduct.product_variant),
        )
        .join(Product, Product.id == CartProduct.product_id)
        .filter(
            Product.source_type.in_(COMPONENT_SOURCE_TYPES),
            Product.source_id.isnot(None),
        )
    )
    if cart_id is not None:
        query = query.filter(CartProduct.cart_id == cart_id)
    if not include_inactive:
        query = query.filter(CartProduct.is_active == True)  # noqa: E712
    if source_type is not None:
        query = query.filter(Product.source_type == source_type)
    if source_ids:
        query = query.filter(Product.source_id.in_(list(dict.fromkeys(source_ids))))
    return query


def list_component_project_products(
    db: Session,
    *,
    cart_id: UUID,
    include_inactive: bool = True,
    source_type: str | None = None,
) -> list[CartProduct]:
    return (
        component_project_product_query(
            db,
            cart_id=cart_id,
            include_inactive=include_inactive,
            source_type=source_type,
        )
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc(), CartProduct.id.asc())
        .all()
    )


def get_component_project_product_for_extra_item(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    with_for_update: bool = False,
) -> CartProduct | None:
    source_type = EXTRA_ITEM_TYPE_TO_SOURCE_TYPE.get(item_type)
    if source_type is None:
        raise ValueError(f"Unsupported extra item_type: {item_type}")

    query = component_project_product_query(
        db,
        cart_id=cart_id,
        include_inactive=True,
        source_type=source_type,
    ).filter(
        or_(
            CartProduct.id == item_id,
            and_(
                CartProduct.migrated_from_type == item_type,
                CartProduct.migrated_from_id == item_id,
            ),
        )
    )
    if with_for_update:
        query = query.with_for_update()
    return query.first()


def draft_project_ids_for_component_sources(
    db: Session,
    *,
    source_type: str,
    source_ids: list[UUID],
) -> list[UUID]:
    normalized_source_ids = list(dict.fromkeys(source_ids))
    if not normalized_source_ids:
        return []
    return [
        cart_id
        for (cart_id,) in (
            db.query(Cart.id)
            .join(CartProduct, CartProduct.cart_id == Cart.id)
            .join(Product, Product.id == CartProduct.product_id)
            .filter(
                Cart.is_teklif == True,  # noqa: E712
                CartProduct.is_active == True,  # noqa: E712
                Product.source_type == source_type,
                Product.source_id.in_(normalized_source_ids),
            )
            .distinct()
            .all()
        )
    ]
