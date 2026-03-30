from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.customer_group import CustomerGroup
from app.models.currency_rate import CurrencyRate
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.price_list import PriceList, PriceListItem
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.remote import Remote


TWO_PLACES = Decimal("0.01")
HOME_CURRENCY = "TRY"
FX_CACHE_TTL_SECONDS = 300
_FX_CACHE: dict[tuple[str, str], tuple[Decimal, datetime]] = {}


@dataclass
class ResolvedPrice:
    unit_price_try: Decimal
    price_currency: str
    fx_rate_to_try: Decimal
    source_unit_price: Decimal


def _as_price(value, *, fallback_zero: bool) -> float | None:
    if value is None:
        return 0.0 if fallback_zero else None
    return float(value)


def get_profile_price_pair(profile, *, fallback_zero: bool = True) -> tuple[float | None, float | None, bool]:
    if profile is None:
        value = 0.0 if fallback_zero else None
        return value, value, False

    press_raw = getattr(profile, "press_price", None)
    painted_raw = getattr(profile, "painted_price", None)
    has_custom = (press_raw is not None) or (painted_raw is not None)

    press = _as_price(press_raw if press_raw is not None else painted_raw, fallback_zero=fallback_zero)
    painted = _as_price(painted_raw if painted_raw is not None else press_raw, fallback_zero=fallback_zero)
    return press, painted, has_custom


def _resolve_item_price_with_selected_price_list(
    db: Session,
    *,
    price_list: PriceList | None,
    item_type: str,
    item_id: UUID,
    base_price: Decimal,
    is_painted: bool = False,
) -> ResolvedPrice:
    if price_list is None:
        final_amount = _money(base_price)
        return ResolvedPrice(
            unit_price_try=final_amount,
            price_currency=HOME_CURRENCY,
            fx_rate_to_try=Decimal("1"),
            source_unit_price=final_amount,
        )

    list_currency = _normalize_currency(getattr(price_list, "currency", HOME_CURRENCY))
    if list_currency == HOME_CURRENCY:
        base_in_list_currency = base_price
    else:
        base_in_list_currency, _ = _convert_currency(
            db,
            amount=base_price,
            from_currency=HOME_CURRENCY,
            to_currency=list_currency,
        )

    item_rule = (
        db.query(PriceListItem)
        .filter(
            PriceListItem.price_list_id == price_list.id,
            PriceListItem.item_type == item_type,
            PriceListItem.item_id == item_id,
        )
        .first()
    )

    # Legacy tolerance:
    # older rows may still carry fixed_price for profile items. Prefer the
    # dedicated profile fields when present, otherwise treat fixed_price as a
    # fallback for both press and painted reads instead of failing the whole
    # requirements response.
    profile_fixed_fallback = None
    if item_type == "profile" and item_rule is not None and item_rule.fixed_price is not None:
        profile_fixed_fallback = _money(_to_decimal(item_rule.fixed_price, "0"))

    source_amount = Decimal("0")
    if item_type == "profile" and item_rule is not None and price_list.price_type == "fixed":
        fixed_value = item_rule.fixed_painted_price if is_painted else item_rule.fixed_press_price
        if fixed_value is not None or profile_fixed_fallback is not None:
            source_amount = (
                _money(_to_decimal(fixed_value, "0"))
                if fixed_value is not None
                else profile_fixed_fallback
            )
            if list_currency == HOME_CURRENCY:
                return ResolvedPrice(
                    unit_price_try=source_amount,
                    price_currency=list_currency,
                    fx_rate_to_try=Decimal("1"),
                    source_unit_price=source_amount,
                )
            converted, fx_rate = _convert_currency(
                db,
                amount=source_amount,
                from_currency=list_currency,
                to_currency=HOME_CURRENCY,
            )
            return ResolvedPrice(
                unit_price_try=converted,
                price_currency=list_currency,
                fx_rate_to_try=fx_rate,
                source_unit_price=source_amount,
            )

    if (
        price_list.price_type == "fixed"
        and item_type != "profile"
        and item_rule is not None
        and item_rule.fixed_price is not None
    ):
        source_amount = _money(_to_decimal(item_rule.fixed_price, "0"))
        if list_currency == HOME_CURRENCY:
            return ResolvedPrice(
                unit_price_try=source_amount,
                price_currency=list_currency,
                fx_rate_to_try=Decimal("1"),
                source_unit_price=source_amount,
            )
        converted, fx_rate = _convert_currency(
            db,
            amount=source_amount,
            from_currency=list_currency,
            to_currency=HOME_CURRENCY,
        )
        return ResolvedPrice(
            unit_price_try=converted,
            price_currency=list_currency,
            fx_rate_to_try=fx_rate,
            source_unit_price=source_amount,
        )

    multiplier = _to_decimal(price_list.default_multiplier, "1")
    if item_rule is not None and item_rule.multiplier is not None:
        multiplier = _to_decimal(item_rule.multiplier, "1")
    source_amount = _money(base_in_list_currency * multiplier)

    if list_currency == HOME_CURRENCY:
        return ResolvedPrice(
            unit_price_try=source_amount,
            price_currency=list_currency,
            fx_rate_to_try=Decimal("1"),
            source_unit_price=source_amount,
        )

    converted, fx_rate = _convert_currency(
        db,
        amount=source_amount,
        from_currency=list_currency,
        to_currency=HOME_CURRENCY,
    )
    return ResolvedPrice(
        unit_price_try=converted,
        price_currency=list_currency,
        fx_rate_to_try=fx_rate,
        source_unit_price=source_amount,
    )


def get_effective_profile_price_pair(
    db: Session,
    *,
    profile,
    customer_id: UUID | None,
    dealer_id: UUID | None,
    price_list: PriceList | None = None,
    fallback_zero: bool = True,
) -> tuple[float | None, float | None, Literal["price_list", "profile", "fallback"]]:
    if profile is None:
        value = 0.0 if fallback_zero else None
        return value, value, "fallback"

    effective_price_list = price_list or get_effective_price_list(
        db,
        customer_id=customer_id,
        dealer_id=dealer_id,
    )
    if effective_price_list is not None:
        press_base = _to_decimal(getattr(profile, "press_price", None), "0" if fallback_zero else "0")
        painted_base = _to_decimal(getattr(profile, "painted_price", None), "0" if fallback_zero else "0")
        press_resolved = _resolve_item_price_with_selected_price_list(
            db,
            price_list=effective_price_list,
            item_type="profile",
            item_id=profile.id,
            base_price=press_base,
            is_painted=False,
        )
        painted_resolved = _resolve_item_price_with_selected_price_list(
            db,
            price_list=effective_price_list,
            item_type="profile",
            item_id=profile.id,
            base_price=painted_base,
            is_painted=True,
        )
        return float(press_resolved.unit_price_try), float(painted_resolved.unit_price_try), "price_list"

    press, painted, has_custom = get_profile_price_pair(profile, fallback_zero=fallback_zero)
    return press, painted, ("profile" if has_custom else "fallback")


def get_project_effective_price_pair(
    db: Session,
    cart,
    profile,
    price_list: PriceList | None = None,
    *,
    fallback_zero: bool = True,
) -> tuple[float | None, float | None, Literal["price_list", "profile", "fallback"]]:
    return get_effective_profile_price_pair(
        db,
        profile=profile,
        customer_id=getattr(cart, "customer_id", None),
        dealer_id=getattr(cart, "created_by", None),
        price_list=price_list,
        fallback_zero=fallback_zero,
    )


def resolve_unit_price(cart, profile, is_painted: bool, *, fallback_zero: bool = True) -> float | None:
    press, painted, _ = get_profile_price_pair(profile, fallback_zero=fallback_zero)
    return painted if bool(is_painted) else press


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    return Decimal(str(value))


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _normalize_currency(value: str | None) -> str:
    normalized = str(value or HOME_CURRENCY).strip().upper()
    if len(normalized) < 3:
        raise ValueError("Invalid currency code")
    return normalized


def _get_cached_fx_rate(base_currency: str, quote_currency: str) -> Decimal | None:
    key = (base_currency, quote_currency)
    cached = _FX_CACHE.get(key)
    if cached is None:
        return None
    rate, expires_at = cached
    if datetime.now(timezone.utc) > expires_at:
        _FX_CACHE.pop(key, None)
        return None
    return rate


def _set_cached_fx_rate(base_currency: str, quote_currency: str, rate: Decimal) -> None:
    key = (base_currency, quote_currency)
    _FX_CACHE[key] = (
        rate,
        datetime.now(timezone.utc) + timedelta(seconds=FX_CACHE_TTL_SECONDS),
    )


def invalidate_exchange_rate_cache(
    *,
    base_currency: str | None = None,
    quote_currency: str | None = None,
) -> None:
    if base_currency is None and quote_currency is None:
        _FX_CACHE.clear()
        return

    base = _normalize_currency(base_currency) if base_currency is not None else None
    quote = _normalize_currency(quote_currency) if quote_currency is not None else None

    keys_to_drop: list[tuple[str, str]] = []
    for cache_base, cache_quote in list(_FX_CACHE.keys()):
        if base is not None and cache_base != base:
            continue
        if quote is not None and cache_quote != quote:
            continue
        keys_to_drop.append((cache_base, cache_quote))

    if base is not None and quote is not None:
        keys_to_drop.append((quote, base))

    for key in keys_to_drop:
        _FX_CACHE.pop(key, None)


def _get_direct_rate(db: Session, *, base_currency: str, quote_currency: str) -> Decimal | None:
    row = (
        db.query(CurrencyRate)
        .filter(
            CurrencyRate.base_currency == base_currency,
            CurrencyRate.quote_currency == quote_currency,
            CurrencyRate.is_active == True,  # noqa: E712
        )
        .order_by(CurrencyRate.fetched_at.desc(), CurrencyRate.updated_at.desc())
        .first()
    )
    if row is None:
        return None
    return _to_decimal(row.rate, "0")


def get_exchange_rate(
    db: Session,
    *,
    base_currency: str,
    quote_currency: str,
) -> Decimal | None:
    base = _normalize_currency(base_currency)
    quote = _normalize_currency(quote_currency)
    if base == quote:
        return Decimal("1")

    cached = _get_cached_fx_rate(base, quote)
    if cached is not None:
        return cached

    direct = _get_direct_rate(db, base_currency=base, quote_currency=quote)
    if direct is not None and direct > 0:
        _set_cached_fx_rate(base, quote, direct)
        return direct

    inverse = _get_direct_rate(db, base_currency=quote, quote_currency=base)
    if inverse is not None and inverse > 0:
        converted = (Decimal("1") / inverse).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)
        _set_cached_fx_rate(base, quote, converted)
        return converted
    return None


def _convert_currency(
    db: Session,
    *,
    amount: Decimal,
    from_currency: str,
    to_currency: str,
) -> tuple[Decimal, Decimal]:
    src = _normalize_currency(from_currency)
    dst = _normalize_currency(to_currency)
    if src == dst:
        return _money(amount), Decimal("1")

    rate = get_exchange_rate(db, base_currency=src, quote_currency=dst)
    if rate is None or rate <= 0:
        raise ValueError(f"Missing exchange rate {src}/{dst}")
    return _money(amount * rate), rate


def get_effective_price_list(
    db: Session,
    *,
    customer_id: UUID | None,
    dealer_id: UUID | None,
) -> PriceList | None:
    if customer_id is not None:
        customer_list = (
            db.query(PriceList)
            .join(CustomerGroup, CustomerGroup.price_list_id == PriceList.id)
            .join(Customer, Customer.customer_group_id == CustomerGroup.id)
            .filter(
                Customer.id == customer_id,
                Customer.is_deleted == False,  # noqa: E712
                CustomerGroup.is_active == True,  # noqa: E712
                PriceList.is_active == True,  # noqa: E712
            )
            .first()
        )
        if customer_list is not None:
            return customer_list

    if dealer_id is not None:
        dealer = (
            db.query(AppUser)
            .filter(
                AppUser.id == dealer_id,
                AppUser.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if dealer is not None and dealer.price_list_id is not None:
            dealer_list = (
                db.query(PriceList)
                .filter(
                    PriceList.id == dealer.price_list_id,
                    PriceList.is_active == True,  # noqa: E712
                )
                .first()
            )
            if dealer_list is not None:
                return dealer_list

    return (
        db.query(PriceList)
        .filter(
            PriceList.is_default == True,  # noqa: E712
            PriceList.is_active == True,  # noqa: E712
        )
        .first()
    )


def _resolve_base_profile_price(
    db: Session,
    *,
    profile_id: UUID,
    is_painted: bool,
    cart,
    fallback_zero: bool,
) -> Decimal:
    profile = (
        db.query(Profile)
        .filter(
            Profile.id == profile_id,
            Profile.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if profile is None:
        return Decimal("0") if fallback_zero else Decimal("0")
    value = resolve_unit_price(cart, profile, is_painted=is_painted, fallback_zero=fallback_zero)
    return _to_decimal(value, "0")


def resolve_product_source_base_price(
    db: Session,
    *,
    product: Product,
    is_painted: bool = False,
    cart=None,
    fallback_zero: bool = True,
    area_m2: Decimal | None = None,
) -> Decimal:
    if (
        getattr(product, "product_type", "component") == "component"
        and getattr(product, "source_type", None) is not None
        and getattr(product, "source_id", None) is not None
    ):
        source_type = str(product.source_type)
        source_id = product.source_id

        if source_type == "profile":
            source_variant_id = getattr(product, "source_variant_id", None)
            price_mode = str(getattr(product, "price_mode", "default") or "default").strip().lower()
            if source_variant_id is not None and price_mode in {"press", "painted"}:
                profile = (
                    db.query(Profile)
                    .filter(
                        Profile.id == source_id,
                        Profile.is_deleted == False,  # noqa: E712
                    )
                    .first()
                )
                if profile is None:
                    return Decimal("0")
                variant = (
                    db.query(ProfileLength)
                    .filter(
                        ProfileLength.id == source_variant_id,
                        ProfileLength.profile_id == source_id,
                        ProfileLength.is_active == True,  # noqa: E712
                    )
                    .first()
                )
                if variant is None:
                    return Decimal("0")
                unit_price = _to_decimal(
                    getattr(profile, "painted_price", None) if price_mode == "painted" else getattr(profile, "press_price", None),
                    "0",
                )
                length_mm = _to_decimal(getattr(variant, "length_mm", None), "0")
                return unit_price * length_mm
            return _resolve_base_profile_price(
                db,
                profile_id=source_id,
                is_painted=is_painted,
                cart=cart,
                fallback_zero=fallback_zero,
            )

        if source_type == "glass_type":
            row = (
                db.query(GlassType)
                .filter(GlassType.id == source_id, GlassType.is_deleted == False)  # noqa: E712
                .first()
            )
            return _to_decimal(getattr(row, "unit_price", None), "0") * (
                area_m2 if area_m2 is not None else Decimal("1")
            )

        if source_type == "other_material":
            row = (
                db.query(OtherMaterial)
                .filter(OtherMaterial.id == source_id, OtherMaterial.is_deleted == False)  # noqa: E712
                .first()
            )
            source_variant_id = getattr(product, "source_variant_id", None)
            if source_variant_id is not None:
                variant = (
                    db.query(OtherMaterialVariant)
                    .filter(
                        OtherMaterialVariant.id == source_variant_id,
                        OtherMaterialVariant.material_id == source_id,
                        OtherMaterialVariant.is_active == True,  # noqa: E712
                    )
                    .first()
                )
                if variant is not None:
                    return _to_decimal(getattr(variant, "unit_price_override", None), "0")
            return _to_decimal(getattr(row, "unit_price", None), "0")

        if source_type == "remote":
            row = (
                db.query(Remote)
                .filter(Remote.id == source_id, Remote.is_deleted == False)  # noqa: E712
                .first()
            )
            return _to_decimal(getattr(row, "price", None), "0")

    return _to_decimal(getattr(product, "base_price", None), "0")


def _component_source_price_list_item_type(source_type: str | None) -> str | None:
    mapping = {
        "profile": "profile",
        "glass_type": "glass",
        "other_material": "other_material",
        "remote": "remote",
    }
    return mapping.get(str(source_type or ""))


def _product_price_list_item_rule(
    db: Session,
    *,
    price_list_id: UUID,
    product_id: UUID,
) -> PriceListItem | None:
    return (
        db.query(PriceListItem)
        .filter(
            PriceListItem.price_list_id == price_list_id,
            PriceListItem.item_type == "product",
            PriceListItem.item_id == product_id,
        )
        .first()
    )


def _has_explicit_product_base_override(
    *,
    product: Product,
    variant: ProductVariant | None,
) -> bool:
    if variant is not None and getattr(variant, "price_override", None) is not None:
        return True
    return _to_decimal(getattr(product, "base_price", None), "0") > Decimal("0")


def _resolve_product_price_with_source_fallback(
    db: Session,
    *,
    product: Product,
    customer_id: UUID | None,
    dealer_id: UUID | None,
    is_painted: bool,
    cart,
    fallback_zero: bool,
    variant_id: UUID | None,
) -> ResolvedPrice:
    variant = None
    if variant_id is not None:
        variant = (
            db.query(ProductVariant)
            .filter(
                ProductVariant.id == variant_id,
                ProductVariant.product_id == product.id,
            )
            .first()
        )

    price_list = get_effective_price_list(
        db,
        customer_id=customer_id,
        dealer_id=dealer_id,
    )
    source_item_type = _component_source_price_list_item_type(getattr(product, "source_type", None))
    source_id = getattr(product, "source_id", None)
    product_rule = (
        _product_price_list_item_rule(db, price_list_id=price_list.id, product_id=product.id)
        if price_list is not None
        else None
    )

    if (
        source_item_type is None
        or source_id is None
        or product_rule is not None
        or _has_explicit_product_base_override(product=product, variant=variant)
    ):
        base_price = _resolve_base_item_price(
            db,
            item_type="product",
            item_id=product.id,
            is_painted=is_painted,
            cart=cart,
            fallback_zero=fallback_zero,
            variant_id=variant_id,
        )
        return _resolve_item_price_with_selected_price_list(
            db,
            price_list=price_list,
            item_type="product",
            item_id=product.id,
            base_price=base_price,
            is_painted=is_painted,
        )

    source_base_price = resolve_product_source_base_price(
        db,
        product=product,
        is_painted=is_painted,
        cart=cart,
        fallback_zero=fallback_zero,
    )
    return _resolve_item_price_with_selected_price_list(
        db,
        price_list=price_list,
        item_type=source_item_type,
        item_id=source_id,
        base_price=source_base_price,
        is_painted=is_painted,
    )


def _resolve_base_item_price(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    is_painted: bool,
    cart,
    fallback_zero: bool,
    variant_id: UUID | None = None,
) -> Decimal:
    if item_type == "profile":
        return _resolve_base_profile_price(
            db,
            profile_id=item_id,
            is_painted=is_painted,
            cart=cart,
            fallback_zero=fallback_zero,
        )

    if item_type == "glass":
        row = (
            db.query(GlassType)
            .filter(GlassType.id == item_id, GlassType.is_deleted == False)  # noqa: E712
            .first()
        )
        return _to_decimal(getattr(row, "unit_price", None), "0")

    if item_type == "other_material":
        row = (
            db.query(OtherMaterial)
            .filter(OtherMaterial.id == item_id, OtherMaterial.is_deleted == False)  # noqa: E712
            .first()
        )
        return _to_decimal(getattr(row, "unit_price", None), "0")

    if item_type == "remote":
        row = (
            db.query(Remote)
            .filter(Remote.id == item_id, Remote.is_deleted == False)  # noqa: E712
            .first()
        )
        return _to_decimal(getattr(row, "price", None), "0")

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
            return Decimal("0") if fallback_zero else Decimal("0")

        if variant_id is not None:
            variant = (
                db.query(ProductVariant)
                .filter(
                    ProductVariant.id == variant_id,
                    ProductVariant.product_id == item_id,
                )
                .first()
            )
            if variant is not None and variant.price_override is not None:
                return _to_decimal(variant.price_override, "0")

        if _to_decimal(getattr(row, "base_price", None), "0") > Decimal("0"):
            return _to_decimal(getattr(row, "base_price", None), "0")

        return resolve_product_source_base_price(
            db,
            product=row,
            is_painted=is_painted,
            cart=cart,
            fallback_zero=fallback_zero,
        )

    raise ValueError("Invalid item_type")


def resolve_item_price(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    customer_id: UUID | None,
    dealer_id: UUID | None,
    is_painted: bool = False,
    cart=None,
    fallback_zero: bool = True,
    variant_id: UUID | None = None,
) -> Decimal:
    return resolve_item_price_with_fx(
        db,
        item_type=item_type,
        item_id=item_id,
        customer_id=customer_id,
        dealer_id=dealer_id,
        is_painted=is_painted,
        cart=cart,
        fallback_zero=fallback_zero,
        variant_id=variant_id,
    ).unit_price_try


def resolve_item_price_with_fx(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    customer_id: UUID | None,
    dealer_id: UUID | None,
    is_painted: bool = False,
    cart=None,
    fallback_zero: bool = True,
    variant_id: UUID | None = None,
) -> ResolvedPrice:
    supported_types = {"profile", "glass", "other_material", "remote", "product"}
    if item_type not in supported_types:
        raise ValueError("Invalid item_type")

    if item_type == "product":
        product = (
            db.query(Product)
            .filter(
                Product.id == item_id,
                Product.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if product is None:
            zero = Decimal("0")
            return ResolvedPrice(
                unit_price_try=zero,
                price_currency=HOME_CURRENCY,
                fx_rate_to_try=Decimal("1"),
                source_unit_price=zero,
            )
        return _resolve_product_price_with_source_fallback(
            db,
            product=product,
            customer_id=customer_id,
            dealer_id=dealer_id,
            is_painted=is_painted,
            cart=cart,
            fallback_zero=fallback_zero,
            variant_id=variant_id,
        )

    base_price = _resolve_base_item_price(
        db,
        item_type=item_type,
        item_id=item_id,
        is_painted=is_painted,
        cart=cart,
        fallback_zero=fallback_zero,
        variant_id=variant_id,
    )
    price_list = get_effective_price_list(
        db,
        customer_id=customer_id,
        dealer_id=dealer_id,
    )
    return _resolve_item_price_with_selected_price_list(
        db,
        price_list=price_list,
        item_type=item_type,
        item_id=item_id,
        base_price=base_price,
        is_painted=is_painted,
    )
