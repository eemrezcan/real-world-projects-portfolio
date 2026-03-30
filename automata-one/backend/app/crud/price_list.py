from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from uuid import UUID

from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.customer_group import CustomerGroup
from app.models.glass_type import GlassType
from app.models.order import Order
from app.models.other_material import OtherMaterial
from app.models.price_list import PriceList, PriceListItem
from app.models.profile import Profile
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.product import Product
from app.models.cart_product import CartProduct
from app.models.remote import Remote
from app.crud import order as order_crud
from app.crud import order_pricing_snapshot as project_pricing_snapshot_crud
from app.crud import cart_product as project_product_crud
from app.services.pricing import resolve_item_price_with_fx
from app.schemas.price_list import PriceListCreate, PriceListItemUpsertIn, PriceListUpdate


TWO_PLACES = Decimal("0.01")
OPEN_ORDER_STATUSES = {"new", "approved", "confirmed", "in_production", "produced", "ready_for_delivery", "in_delivery"}


def _quantize_money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    return Decimal(str(value))


def _set_default_price_list(db: Session, *, selected_id: UUID) -> None:
    (
        db.query(PriceList)
        .filter(
            PriceList.is_default == True,  # noqa: E712
            PriceList.id != selected_id,
        )
        .update({PriceList.is_default: False}, synchronize_session=False)
    )


def _resolve_catalog_item(item_type: str, item_id: UUID, db: Session) -> tuple[str, str | None, Decimal]:
    if item_type == "profile":
        row = (
            db.query(Profile)
            .filter(Profile.id == item_id, Profile.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is None:
            raise ValueError("Catalog item not found")
        price = _to_decimal(row.press_price, "0")
        if price == 0:
            price = _to_decimal(row.unit_price, "0")
        return row.profil_isim, row.profil_kodu, price

    if item_type == "glass":
        row = (
            db.query(GlassType)
            .filter(GlassType.id == item_id, GlassType.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is None:
            raise ValueError("Catalog item not found")
        return row.cam_isim, None, _to_decimal(row.unit_price, "0")

    if item_type == "other_material":
        row = (
            db.query(OtherMaterial)
            .filter(OtherMaterial.id == item_id, OtherMaterial.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is None:
            raise ValueError("Catalog item not found")
        return row.diger_malzeme_isim, None, _to_decimal(row.unit_price, "0")

    if item_type == "remote":
        row = (
            db.query(Remote)
            .filter(Remote.id == item_id, Remote.is_deleted == False)  # noqa: E712
            .first()
        )
        if row is None:
            raise ValueError("Catalog item not found")
        return row.kumanda_isim, None, _to_decimal(row.price, "0")

    if item_type == "product":
        row = (
            db.query(Product)
            .filter(
                Product.id == item_id,
                Product.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if row is None:
            raise ValueError("Catalog item not found")
        return row.name, None, _to_decimal(row.base_price, "0")

    raise ValueError("Invalid item_type")


def _resolve_effective_price(*, price_list: PriceList, item: PriceListItem, base_price: Decimal) -> Decimal:
    profile_fixed_fallback = None
    if item.item_type == "profile" and item.fixed_price is not None:
        profile_fixed_fallback = _quantize_money(_to_decimal(item.fixed_price, "0"))

    if item.item_type == "profile" and price_list.price_type == "fixed":
        if item.fixed_press_price is not None:
            return _quantize_money(_to_decimal(item.fixed_press_price, "0"))
        if item.fixed_painted_price is not None:
            return _quantize_money(_to_decimal(item.fixed_painted_price, "0"))
        if profile_fixed_fallback is not None:
            return profile_fixed_fallback

    if price_list.price_type == "fixed" and item.item_type != "profile" and item.fixed_price is not None:
        return _quantize_money(_to_decimal(item.fixed_price, "0"))

    multiplier = _to_decimal(item.multiplier, None) if item.multiplier is not None else None
    if multiplier is None:
        multiplier = _to_decimal(price_list.default_multiplier, "1")
    return _quantize_money(base_price * multiplier)


def _attach_price_list_item_fields(db: Session, *, price_list: PriceList, items: list[PriceListItem]) -> None:
    for item in items:
        item_name, item_code, base_price = _resolve_catalog_item(item.item_type, item.item_id, db)
        effective = _resolve_effective_price(price_list=price_list, item=item, base_price=base_price)
        setattr(item, "item_name", item_name)
        setattr(item, "item_code", item_code)
        setattr(item, "base_price", base_price)
        setattr(item, "effective_price", effective)


def _attach_price_list_counts(db: Session, rows: list[PriceList]) -> None:
    if not rows:
        return
    ids = [row.id for row in rows]
    counts = {
        list_id: count
        for list_id, count in (
            db.query(PriceListItem.price_list_id, func.count(PriceListItem.id))
            .filter(PriceListItem.price_list_id.in_(ids))
            .group_by(PriceListItem.price_list_id)
            .all()
        )
    }
    for row in rows:
        setattr(row, "item_count", int(counts.get(row.id, 0)))


def get_price_lists_page(
    db: Session,
    *,
    page: int = 1,
    limit: int = 50,
    active_only: bool = False,
    search: str | None = None,
) -> tuple[list[PriceList], int]:
    query = db.query(PriceList)
    if active_only:
        query = query.filter(PriceList.is_active == True)  # noqa: E712
    if search:
        like = f"%{search.strip().lower()}%"
        query = query.filter(func.lower(PriceList.name).like(like))

    total = query.order_by(None).count()
    rows = (
        query.order_by(PriceList.is_default.desc(), PriceList.created_at.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    _attach_price_list_counts(db, rows)
    return rows, total


def get_price_list_by_id(db: Session, price_list_id: UUID) -> PriceList | None:
    row = db.query(PriceList).filter(PriceList.id == price_list_id).first()
    if row is None:
        return None
    _attach_price_list_counts(db, [row])
    return row


def create_price_list(db: Session, data: PriceListCreate) -> PriceList:
    if bool(data.is_default):
        (
            db.query(PriceList)
            .filter(PriceList.is_default == True)  # noqa: E712
            .update({PriceList.is_default: False}, synchronize_session=False)
        )

    row = PriceList(
        name=data.name.strip(),
        description=data.description,
        currency=data.currency.strip().upper(),
        price_type=data.price_type,
        default_multiplier=data.default_multiplier,
        is_active=bool(data.is_active),
        is_default=bool(data.is_default),
    )
    db.add(row)
    db.flush()
    setattr(row, "item_count", 0)
    return row


def update_price_list(
    db: Session,
    *,
    row: PriceList,
    data: PriceListUpdate,
) -> PriceList:
    payload = data.dict(exclude_unset=True)

    if "name" in payload and payload["name"] is not None:
        row.name = payload["name"].strip()
    if "description" in payload:
        row.description = payload["description"]
    if "currency" in payload and payload["currency"] is not None:
        row.currency = payload["currency"].strip().upper()
    if "price_type" in payload and payload["price_type"] is not None:
        row.price_type = payload["price_type"]
    if "default_multiplier" in payload and payload["default_multiplier"] is not None:
        row.default_multiplier = payload["default_multiplier"]
    if "is_active" in payload and payload["is_active"] is not None:
        row.is_active = bool(payload["is_active"])
    if "is_default" in payload and payload["is_default"] is not None:
        row.is_default = bool(payload["is_default"])
        if row.is_default:
            _set_default_price_list(db, selected_id=row.id)

    db.add(row)
    db.flush()
    _attach_price_list_counts(db, [row])
    return row


def delete_price_list(db: Session, *, row: PriceList) -> None:
    if row.is_default:
        raise ValueError("Default price list cannot be deleted")
    db.delete(row)
    db.flush()


def get_price_list_items(db: Session, *, price_list_id: UUID) -> list[PriceListItem]:
    price_list = get_price_list_by_id(db, price_list_id)
    if price_list is None:
        raise ValueError("Price list not found")
    rows = (
        db.query(PriceListItem)
        .filter(PriceListItem.price_list_id == price_list_id)
        .order_by(PriceListItem.item_type.asc(), PriceListItem.created_at.desc())
        .all()
    )
    _attach_price_list_item_fields(db, price_list=price_list, items=rows)
    return rows


def upsert_price_list_item(
    db: Session,
    *,
    price_list: PriceList,
    data: PriceListItemUpsertIn,
) -> PriceListItem:
    _resolve_catalog_item(data.item_type, data.item_id, db)

    if data.item_type == "profile":
        if data.fixed_price is not None:
            raise ValueError("Profile item does not support fixed_price")
    elif data.fixed_press_price is not None or data.fixed_painted_price is not None:
        raise ValueError("fixed_press_price/fixed_painted_price can only be used for profile items")

    row = (
        db.query(PriceListItem)
        .filter(
            PriceListItem.price_list_id == price_list.id,
            PriceListItem.item_type == data.item_type,
            PriceListItem.item_id == data.item_id,
        )
        .first()
    )
    if row is None:
        row = PriceListItem(
            price_list_id=price_list.id,
            item_type=data.item_type,
            item_id=data.item_id,
        )
    row.multiplier = data.multiplier
    row.fixed_price = data.fixed_price
    if data.item_type == "profile":
        row.fixed_press_price = data.fixed_press_price
        row.fixed_painted_price = data.fixed_painted_price
    else:
        row.fixed_press_price = None
        row.fixed_painted_price = None

    db.add(row)
    db.flush()
    _attach_price_list_item_fields(db, price_list=price_list, items=[row])
    return row


def bulk_upsert_price_list_items(
    db: Session,
    *,
    price_list: PriceList,
    items: list[PriceListItemUpsertIn],
) -> list[PriceListItem]:
    out: list[PriceListItem] = []
    for item in items:
        out.append(
            upsert_price_list_item(
                db,
                price_list=price_list,
                data=item,
            )
        )
    return out


def delete_price_list_item(
    db: Session,
    *,
    price_list_id: UUID,
    row_id: UUID,
) -> None:
    row = (
        db.query(PriceListItem)
        .filter(
            PriceListItem.id == row_id,
            PriceListItem.price_list_id == price_list_id,
        )
        .first()
    )
    if row is None:
        raise ValueError("Price list item not found")
    db.delete(row)
    db.flush()


def assign_price_list_to_dealer(
    db: Session,
    *,
    dealer_id: UUID,
    price_list_id: UUID | None,
) -> AppUser:
    dealer = (
        db.query(AppUser)
        .filter(
            AppUser.id == dealer_id,
            AppUser.role == "dealer",
            AppUser.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if dealer is None:
        raise ValueError("Dealer not found")

    if price_list_id is not None:
        price_list = db.query(PriceList).filter(PriceList.id == price_list_id).first()
        if price_list is None:
            raise ValueError("Price list not found")

    dealer.price_list_id = price_list_id
    db.add(dealer)
    db.flush()
    return dealer


def assign_price_list_to_customer_group(
    db: Session,
    *,
    group_id: UUID,
    price_list_id: UUID | None,
) -> CustomerGroup:
    group = db.query(CustomerGroup).filter(CustomerGroup.id == group_id).first()
    if group is None:
        raise ValueError("Customer group not found")

    if price_list_id is not None:
        price_list = db.query(PriceList).filter(PriceList.id == price_list_id).first()
        if price_list is None:
            raise ValueError("Price list not found")

    group.price_list_id = price_list_id
    db.add(group)
    db.flush()
    return group


def _resolve_project_item_price(
    db: Session,
    *,
    cart: Cart,
    item_type: str,
    item_id: UUID,
    is_painted: bool = False,
) -> tuple[Decimal, str, Decimal]:
    resolved = resolve_item_price_with_fx(
        db,
        item_type=item_type,
        item_id=item_id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        is_painted=is_painted,
        cart=cart,
        fallback_zero=True,
    )
    return (
        _quantize_money(_to_decimal(resolved.unit_price_try, "0")),
        str(resolved.price_currency or "TRY"),
        _to_decimal(resolved.fx_rate_to_try, "1").quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP),
    )


def _collect_reprice_project_ids(
    db: Session,
    *,
    dealer_id: UUID | None,
    customer_group_id: UUID | None,
) -> list[UUID]:
    query = db.query(Cart.id).outerjoin(Order, Order.cart_id == Cart.id)

    if dealer_id is not None:
        query = query.filter(Cart.created_by == dealer_id)
    if customer_group_id is not None:
        query = (
            query.join(Customer, Customer.id == Cart.customer_id)
            .filter(
                Customer.customer_group_id == customer_group_id,
                Customer.is_deleted == False,  # noqa: E712
            )
        )

    query = query.filter(
        or_(
            Cart.is_teklif == True,  # noqa: E712
            and_(
                Order.id.isnot(None),
                Order.status.in_(tuple(OPEN_ORDER_STATUSES)),
            ),
        )
    )

    return [cart_id for (cart_id,) in query.distinct().all()]


def run_assignment_reprice(
    db: Session,
    *,
    dealer_id: UUID | None,
    customer_group_id: UUID | None,
    apply_changes: bool,
    actor_id: UUID | None = None,
) -> dict:
    if (dealer_id is None and customer_group_id is None) or (dealer_id is not None and customer_group_id is not None):
        raise ValueError("Provide exactly one scope: dealer_id or customer_group_id")

    cart_ids = _collect_reprice_project_ids(
        db,
        dealer_id=dealer_id,
        customer_group_id=customer_group_id,
    )
    if not cart_ids:
        return {
            "scope": "dealer" if dealer_id is not None else "customer_group",
            "scope_id": dealer_id or customer_group_id,
            "dry_run": not apply_changes,
            "project_count": 0,
            "scanned_rows": 0,
            "changed_rows": 0,
            "changed_by_type": {"profile": 0, "glass": 0, "other_material": 0, "remote": 0, "product": 0},
            "affected_cart_ids": [],
        }

    scanned_rows = 0
    changed_rows = 0
    changed_by_type = {"profile": 0, "glass": 0, "other_material": 0, "remote": 0, "product": 0}
    affected_cart_ids: set[UUID] = set()

    def _apply_if_changed(*, row, cart: Cart, item_type: str, item_id: UUID, is_painted: bool = False) -> None:
        nonlocal scanned_rows, changed_rows
        scanned_rows += 1
        new_price, new_currency, new_fx_rate = _resolve_project_item_price(
            db,
            cart=cart,
            item_type=item_type,
            item_id=item_id,
            is_painted=is_painted,
        )
        current = _quantize_money(_to_decimal(getattr(row, "unit_price", None), "0"))
        current_currency = str(getattr(row, "price_currency", None) or "TRY")
        current_fx_rate = _to_decimal(getattr(row, "fx_rate_to_try", None), "1").quantize(
            Decimal("0.00000001"),
            rounding=ROUND_HALF_UP,
        )
        if current == new_price and current_currency == new_currency and current_fx_rate == new_fx_rate:
            return
        changed_rows += 1
        changed_by_type[item_type] += 1
        affected_cart_ids.add(cart.id)
        if apply_changes:
            row.unit_price = new_price
            row.price_currency = new_currency
            row.fx_rate_to_try = new_fx_rate
            db.add(row)

    profile_rows = (
        db.query(CartSystemProfile, Cart)
        .join(CartSystem, CartSystem.id == CartSystemProfile.cart_system_id)
        .join(Cart, Cart.id == CartSystem.cart_id)
        .filter(
            Cart.id.in_(cart_ids),
            CartSystemProfile.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    for row, cart in profile_rows:
        _apply_if_changed(
            row=row,
            cart=cart,
            item_type="profile",
            item_id=row.profile_id,
            is_painted=bool(getattr(row, "is_painted", False)),
        )

    glass_rows = (
        db.query(CartSystemGlass, Cart)
        .join(CartSystem, CartSystem.id == CartSystemGlass.cart_system_id)
        .join(Cart, Cart.id == CartSystem.cart_id)
        .filter(
            Cart.id.in_(cart_ids),
            CartSystemGlass.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    for row, cart in glass_rows:
        _apply_if_changed(
            row=row,
            cart=cart,
            item_type="glass",
            item_id=row.glass_type_id,
        )

    material_rows = (
        db.query(CartSystemMaterial, Cart)
        .join(CartSystem, CartSystem.id == CartSystemMaterial.cart_system_id)
        .join(Cart, Cart.id == CartSystem.cart_id)
        .filter(
            Cart.id.in_(cart_ids),
            CartSystemMaterial.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    for row, cart in material_rows:
        _apply_if_changed(
            row=row,
            cart=cart,
            item_type="other_material",
            item_id=row.material_id,
        )

    remote_rows = (
        db.query(CartSystemRemote, Cart)
        .join(CartSystem, CartSystem.id == CartSystemRemote.cart_system_id)
        .join(Cart, Cart.id == CartSystem.cart_id)
        .filter(
            Cart.id.in_(cart_ids),
            CartSystemRemote.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    for row, cart in remote_rows:
        _apply_if_changed(
            row=row,
            cart=cart,
            item_type="remote",
            item_id=row.remote_id,
        )

    product_rows = (
        db.query(CartProduct, Cart)
        .join(Cart, Cart.id == CartProduct.cart_id)
        .filter(
            Cart.id.in_(cart_ids),
            CartProduct.is_active == True,  # noqa: E712
        )
        .all()
    )
    for row, cart in product_rows:
        scanned_rows += 1
        product = row.product
        variant = row.product_variant if row.product_variant_id is not None else None
        if product is None:
            raise ValueError("Cart product references missing product")
        if row.product_variant_id is not None and variant is None:
            raise ValueError("Cart product references missing product variant")
        new_price, new_currency, new_fx_rate = project_product_crud.resolve_project_product_price_snapshot(
            db,
            cart=cart,
            product=product,
            variant=variant,
        )
        current = _quantize_money(_to_decimal(getattr(row, "unit_price", None), "0"))
        current_currency = str(getattr(row, "price_currency", None) or "TRY")
        current_fx_rate = _to_decimal(getattr(row, "fx_rate_to_try", None), "1").quantize(
            Decimal("0.00000001"),
            rounding=ROUND_HALF_UP,
        )
        normalized_new_price = _quantize_money(_to_decimal(new_price, "0"))
        normalized_new_fx_rate = _to_decimal(new_fx_rate, "1").quantize(
            Decimal("0.00000001"),
            rounding=ROUND_HALF_UP,
        )
        if (
            current == normalized_new_price
            and current_currency == new_currency
            and current_fx_rate == normalized_new_fx_rate
        ):
            continue
        changed_rows += 1
        changed_by_type["product"] += 1
        affected_cart_ids.add(cart.id)
        if apply_changes:
            row.unit_price = normalized_new_price
            row.price_currency = new_currency
            row.fx_rate_to_try = normalized_new_fx_rate
            db.add(row)

    db.flush()

    if apply_changes and affected_cart_ids:
        affected_orders = (
            db.query(Order, Cart)
            .join(Cart, Cart.id == Order.cart_id)
            .filter(
                Order.cart_id.in_(tuple(affected_cart_ids)),
                Order.status.in_(tuple(OPEN_ORDER_STATUSES)),
            )
            .all()
        )
        for order, cart in affected_orders:
            snapshot = project_pricing_snapshot_crud.create_generated_pricing_snapshot(
                db,
                cart_id=cart.id,
                actor_id=actor_id or cart.created_by,
                mode="default",
                commit=False,
            )
            order_crud.sync_order_financials_from_snapshot(
                db,
                order=order,
                snapshot=snapshot,
            )

    return {
        "scope": "dealer" if dealer_id is not None else "customer_group",
        "scope_id": dealer_id or customer_group_id,
        "dry_run": not apply_changes,
        "project_count": len(cart_ids),
        "scanned_rows": scanned_rows,
        "changed_rows": changed_rows,
        "changed_by_type": changed_by_type,
        "affected_cart_ids": list(affected_cart_ids),
    }
