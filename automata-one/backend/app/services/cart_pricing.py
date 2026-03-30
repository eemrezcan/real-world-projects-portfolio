from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import logging
from threading import Lock
from typing import Literal
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.exceptions import PriceSyncRequiredError
from app.crud import cart_approval_observability as approval_observability_crud
from app.db.session import SessionLocal
from app.models.customer import Customer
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
from app.services.cart_component_products import draft_project_ids_for_component_sources
from app.services.pricing import get_effective_price_list


PRICE_SYNC_REQUIRED_DETAIL = (
    "Fiyatlar guncel degil. Siparis gondermeden once fiyatlari senkronize edin."
)
PRICE_STALE_TRACKING_SUSPEND_KEY = "_price_stale_tracking_suspended"
RETRY_COOLDOWN_SECONDS = 5
RETRY_COOLDOWN_FAILURE_POLICY: Literal["fail_open_with_memory_fallback"] = "fail_open_with_memory_fallback"
_RETRY_COOLDOWN_LOCK = Lock()
_LAST_RETRY_REQUESTS: dict[tuple[UUID, UUID], datetime] = {}
_RETRY_COOLDOWN_BACKEND: Literal["database", "memory"] = "database"
logger = logging.getLogger(__name__)


class RetryCooldownError(ValueError):
    def __init__(self, remaining_seconds: int) -> None:
        super().__init__(f"Retry cooldown is active for {remaining_seconds} seconds")
        self.remaining_seconds = max(int(remaining_seconds), 1)


@contextmanager
def suspend_price_stale_tracking(db: Session):
    depth = int(db.info.get(PRICE_STALE_TRACKING_SUSPEND_KEY, 0) or 0)
    db.info[PRICE_STALE_TRACKING_SUSPEND_KEY] = depth + 1
    try:
        yield
    finally:
        if depth <= 0:
            db.info.pop(PRICE_STALE_TRACKING_SUSPEND_KEY, None)
        else:
            db.info[PRICE_STALE_TRACKING_SUSPEND_KEY] = depth


def is_price_stale_tracking_suspended(db: Session) -> bool:
    return bool(db.info.get(PRICE_STALE_TRACKING_SUSPEND_KEY, 0))


def _use_memory_retry_cooldown() -> bool:
    return _RETRY_COOLDOWN_BACKEND == "memory"


def _fallback_get_retry_request(cart_id: UUID, actor_id: UUID) -> datetime | None:
    with _RETRY_COOLDOWN_LOCK:
        return _LAST_RETRY_REQUESTS.get((cart_id, actor_id))


def _fallback_record_retry_request(
    *,
    cart_id: UUID,
    actor_id: UUID,
    requested_at: datetime,
) -> None:
    with _RETRY_COOLDOWN_LOCK:
        _LAST_RETRY_REQUESTS[(cart_id, actor_id)] = requested_at


def _cooldown_db(db: Session | None) -> Session:
    if db is not None:
        return db
    return SessionLocal()


def clear_price_sync_retry_runtime_state(
    *,
    cart_id: UUID | None = None,
    actor_id: UUID | None = None,
    db: Session | None = None,
) -> None:
    with _RETRY_COOLDOWN_LOCK:
        if cart_id is None and actor_id is None:
            _LAST_RETRY_REQUESTS.clear()
        else:
            keys_to_clear = [
                key
                for key in _LAST_RETRY_REQUESTS
                if (cart_id is None or key[0] == cart_id) and (actor_id is None or key[1] == actor_id)
            ]
            for key in keys_to_clear:
                _LAST_RETRY_REQUESTS.pop(key, None)

    if _use_memory_retry_cooldown():
        return
    if db is None:
        return

    managed_db = False
    runtime_db = _cooldown_db(db)
    try:
        approval_observability_crud.clear_retry_cooldown_state(
            runtime_db,
            cart_id=cart_id,
            actor_id=actor_id,
        )
        runtime_db.commit()
    except Exception:
        runtime_db.rollback()
        logger.exception(
            "retry_cooldown_clear_failed cart_id=%s actor_id=%s policy=%s",
            cart_id,
            actor_id,
            RETRY_COOLDOWN_FAILURE_POLICY,
        )


def enforce_retry_cooldown(
    *,
    cart_id: UUID,
    actor_id: UUID,
    now: datetime | None = None,
    cooldown_seconds: int = RETRY_COOLDOWN_SECONDS,
    db: Session | None = None,
) -> None:
    observed_at = now or datetime.now(timezone.utc)
    if _use_memory_retry_cooldown():
        last_requested_at = _fallback_get_retry_request(cart_id, actor_id)
    else:
        last_requested_at = None
        managed_db = db is None
        runtime_db = _cooldown_db(db)
        try:
            last_requested_at = approval_observability_crud.get_retry_cooldown_requested_at(
                runtime_db,
                cart_id=cart_id,
                actor_id=actor_id,
            )
        except Exception:
            logger.exception(
                "retry_cooldown_load_failed cart_id=%s actor_id=%s policy=%s",
                cart_id,
                actor_id,
                RETRY_COOLDOWN_FAILURE_POLICY,
            )
            last_requested_at = _fallback_get_retry_request(cart_id, actor_id)
        finally:
            if managed_db:
                runtime_db.close()

    if last_requested_at is None:
        return

    elapsed_seconds = max((observed_at - last_requested_at).total_seconds(), 0)
    if elapsed_seconds >= cooldown_seconds:
        return

    remaining_seconds = max(int(cooldown_seconds - elapsed_seconds), 1)
    raise RetryCooldownError(remaining_seconds=remaining_seconds)


def record_retry_cooldown_request(
    *,
    cart_id: UUID,
    actor_id: UUID,
    requested_at: datetime | None = None,
    db: Session | None = None,
) -> None:
    observed_at = requested_at or datetime.now(timezone.utc)
    _fallback_record_retry_request(
        cart_id=cart_id,
        actor_id=actor_id,
        requested_at=observed_at,
    )
    if _use_memory_retry_cooldown():
        return

    managed_db = db is None
    runtime_db = _cooldown_db(db)
    try:
        approval_observability_crud.upsert_retry_cooldown_request(
            runtime_db,
            cart_id=cart_id,
            actor_id=actor_id,
            requested_at=observed_at,
        )
        if managed_db:
            runtime_db.commit()
    except Exception:
        if managed_db:
            runtime_db.rollback()
        logger.exception(
            "retry_cooldown_record_failed cart_id=%s actor_id=%s policy=%s",
            cart_id,
            actor_id,
            RETRY_COOLDOWN_FAILURE_POLICY,
        )
    finally:
        if managed_db:
            runtime_db.close()


def ensure_project_prices_synced(cart: Cart) -> None:
    if bool(getattr(cart, "price_stale", False)):
        raise PriceSyncRequiredError(PRICE_SYNC_REQUIRED_DETAIL)


def project_prices_require_refresh(cart: Cart | None) -> bool:
    if cart is None:
        return True
    if bool(getattr(cart, "price_stale", False)):
        return True
    return getattr(cart, "price_last_synced_at", None) is None


def mark_projects_price_stale_by_ids(
    db: Session,
    *,
    cart_ids: list[UUID],
    commit: bool = False,
    flush: bool = True,
) -> int:
    normalized_ids = list(dict.fromkeys(cart_ids))
    if not normalized_ids:
        return 0
    updated = (
        db.query(Cart)
        .filter(
            Cart.id.in_(normalized_ids),
            Cart.is_teklif == True,  # noqa: E712
        )
        .update({Cart.price_stale: True}, synchronize_session="fetch")
    )
    if commit:
        db.commit()
    elif flush:
        db.flush()
    return int(updated or 0)


def mark_project_price_stale(
    db: Session,
    *,
    cart_id: UUID,
    commit: bool = False,
    flush: bool = True,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=[cart_id],
        commit=commit,
        flush=flush,
    )


def mark_project_prices_fresh(
    db: Session,
    *,
    cart_id: UUID,
    synced_at: datetime | None = None,
    commit: bool = False,
) -> None:
    row = db.query(Cart).filter(Cart.id == cart_id).first()
    if row is None:
        raise ValueError("Cart not found")
    row.price_stale = False
    row.price_last_synced_at = synced_at or datetime.now(timezone.utc)
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()


def mark_projects_price_fresh_by_ids(
    db: Session,
    *,
    cart_ids: list[UUID],
    synced_at: datetime | None = None,
    commit: bool = False,
) -> int:
    normalized_ids = list(dict.fromkeys(cart_ids))
    if not normalized_ids:
        return 0
    effective_synced_at = synced_at or datetime.now(timezone.utc)
    updated = (
        db.query(Cart)
        .filter(
            Cart.id.in_(normalized_ids),
            Cart.is_teklif == True,  # noqa: E712
        )
        .update(
            {
                Cart.price_stale: False,
                Cart.price_last_synced_at: effective_synced_at,
            },
            synchronize_session=False,
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return int(updated or 0)


def mark_all_draft_projects_price_stale(
    db: Session,
    *,
    commit: bool = False,
    flush: bool = True,
) -> int:
    updated = (
        db.query(Cart)
        .filter(Cart.is_teklif == True)  # noqa: E712
        .update({Cart.price_stale: True}, synchronize_session="fetch")
    )
    if commit:
        db.commit()
    elif flush:
        db.flush()
    return int(updated or 0)


def _draft_project_ids_by_project_query(query) -> list[UUID]:
    return [cart_id for (cart_id,) in query.distinct().all()]


def _draft_project_ids_for_component_product_source(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
) -> list[UUID]:
    return _draft_project_ids_by_project_query(
        db.query(Cart.id)
        .join(CartProduct, CartProduct.cart_id == Cart.id)
        .join(Product, Product.id == CartProduct.product_id)
        .filter(
            Product.source_type == source_type,
            Product.source_id == source_id,
            CartProduct.is_active == True,  # noqa: E712
            Cart.is_teklif == True,  # noqa: E712
        )
    )


def draft_project_ids_for_customer(db: Session, *, customer_id: UUID) -> list[UUID]:
    return _draft_project_ids_by_project_query(
        db.query(Cart.id).filter(
            Cart.customer_id == customer_id,
            Cart.is_teklif == True,  # noqa: E712
        )
    )


def mark_draft_projects_price_stale_for_customer(
    db: Session,
    *,
    customer_id: UUID,
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_customer(db, customer_id=customer_id),
        commit=commit,
    )


def draft_project_ids_for_dealer(db: Session, *, dealer_id: UUID) -> list[UUID]:
    return _draft_project_ids_by_project_query(
        db.query(Cart.id).filter(
            Cart.created_by == dealer_id,
            Cart.is_teklif == True,  # noqa: E712
        )
    )


def mark_draft_projects_price_stale_for_dealer(
    db: Session,
    *,
    dealer_id: UUID,
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_dealer(db, dealer_id=dealer_id),
        commit=commit,
    )


def draft_project_ids_for_customer_group(db: Session, *, customer_group_id: UUID) -> list[UUID]:
    query = (
        db.query(Cart.id)
        .join(Customer, Customer.id == Cart.customer_id)
        .filter(
            Customer.customer_group_id == customer_group_id,
            Customer.is_deleted == False,  # noqa: E712
            Cart.is_teklif == True,  # noqa: E712
        )
    )
    return _draft_project_ids_by_project_query(query)


def mark_draft_projects_price_stale_for_customer_group(
    db: Session,
    *,
    customer_group_id: UUID,
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_customer_group(db, customer_group_id=customer_group_id),
        commit=commit,
    )


def draft_project_ids_for_profile_ids(db: Session, *, profile_ids: list[UUID]) -> list[UUID]:
    if not profile_ids:
        return []
    normalized_ids = list(dict.fromkeys(profile_ids))
    direct_ids = _draft_project_ids_by_project_query(
        db.query(Cart.id)
        .join(CartSystem, CartSystem.cart_id == Cart.id)
        .join(CartSystemProfile, CartSystemProfile.cart_system_id == CartSystem.id)
        .filter(
            CartSystemProfile.profile_id.in_(normalized_ids),
            Cart.is_teklif == True,  # noqa: E712
        )
    )
    component_product_ids = draft_project_ids_for_component_sources(
        db,
        source_type="profile",
        source_ids=normalized_ids,
    )
    return list(dict.fromkeys(direct_ids + component_product_ids))


def mark_draft_projects_price_stale_for_profile_ids(
    db: Session,
    *,
    profile_ids: list[UUID],
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_profile_ids(db, profile_ids=profile_ids),
        commit=commit,
    )


def draft_project_ids_for_catalog_item(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
) -> list[UUID]:
    if item_type == "profile":
        return draft_project_ids_for_profile_ids(db, profile_ids=[item_id])

    if item_type == "glass":
        direct_ids = _draft_project_ids_by_project_query(
            db.query(Cart.id)
            .join(CartSystem, CartSystem.cart_id == Cart.id)
            .join(CartSystemGlass, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(
                CartSystemGlass.glass_type_id == item_id,
                Cart.is_teklif == True,  # noqa: E712
            )
        )
        product_ids = draft_project_ids_for_component_sources(
            db,
            source_type="glass_type",
            source_ids=[item_id],
        )
        return list(dict.fromkeys(direct_ids + product_ids))

    if item_type == "other_material":
        direct_ids = _draft_project_ids_by_project_query(
            db.query(Cart.id)
            .join(CartSystem, CartSystem.cart_id == Cart.id)
            .join(CartSystemMaterial, CartSystemMaterial.cart_system_id == CartSystem.id)
            .filter(
                CartSystemMaterial.material_id == item_id,
                Cart.is_teklif == True,  # noqa: E712
            )
        )
        product_ids = draft_project_ids_for_component_sources(
            db,
            source_type="other_material",
            source_ids=[item_id],
        )
        return list(dict.fromkeys(direct_ids + product_ids))

    if item_type == "remote":
        direct_ids = _draft_project_ids_by_project_query(
            db.query(Cart.id)
            .join(CartSystem, CartSystem.cart_id == Cart.id)
            .join(CartSystemRemote, CartSystemRemote.cart_system_id == CartSystem.id)
            .filter(
                CartSystemRemote.remote_id == item_id,
                Cart.is_teklif == True,  # noqa: E712
            )
        )
        product_ids = draft_project_ids_for_component_sources(
            db,
            source_type="remote",
            source_ids=[item_id],
        )
        return list(dict.fromkeys(direct_ids + product_ids))

    if item_type == "product":
        return _draft_project_ids_by_project_query(
            db.query(Cart.id)
            .join(CartProduct, CartProduct.cart_id == Cart.id)
            .filter(
                CartProduct.product_id == item_id,
                Cart.is_teklif == True,  # noqa: E712
            )
        )

    raise ValueError("Invalid item_type")


def mark_draft_projects_price_stale_for_catalog_item(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_catalog_item(db, item_type=item_type, item_id=item_id),
        commit=commit,
    )


def draft_project_ids_for_product_variant(db: Session, *, product_variant_id: UUID) -> list[UUID]:
    return _draft_project_ids_by_project_query(
        db.query(Cart.id)
        .join(CartProduct, CartProduct.cart_id == Cart.id)
        .filter(
            CartProduct.product_variant_id == product_variant_id,
            Cart.is_teklif == True,  # noqa: E712
        )
    )


def mark_draft_projects_price_stale_for_product_variant(
    db: Session,
    *,
    product_variant_id: UUID,
    commit: bool = False,
) -> int:
    cart_ids = draft_project_ids_for_product_variant(
        db,
        product_variant_id=product_variant_id,
    )
    return mark_projects_price_stale_by_ids(db, cart_ids=cart_ids, commit=commit)


def draft_project_ids_for_effective_price_list(db: Session, *, price_list_id: UUID) -> list[UUID]:
    cart_ids: list[UUID] = []
    projects = (
        db.query(Cart)
        .filter(Cart.is_teklif == True)  # noqa: E712
        .all()
    )
    for cart in projects:
        effective = get_effective_price_list(
            db,
            customer_id=cart.customer_id,
            dealer_id=cart.created_by,
        )
        if effective is not None and effective.id == price_list_id:
            cart_ids.append(cart.id)
    return list(dict.fromkeys(cart_ids))


def mark_draft_projects_price_stale_for_price_list(
    db: Session,
    *,
    price_list_id: UUID,
    commit: bool = False,
) -> int:
    return mark_projects_price_stale_by_ids(
        db,
        cart_ids=draft_project_ids_for_effective_price_list(db, price_list_id=price_list_id),
        commit=commit,
    )
