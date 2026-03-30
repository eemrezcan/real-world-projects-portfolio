from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable
from uuid import UUID

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session as OrmSession

from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.customer_group import CustomerGroup
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.price_list import PriceList, PriceListItem
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_optimization import CartOptimization
from app.models.cart_product import CartProduct
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.remote import Remote
from app.models.system_remote_template import SystemRemoteTemplate
from app.services import cart_pricing


_REQUEST_KEY = "_price_stale_invalidation_request"
_PROJECT_FIELDS = {"customer_id", "created_by", "press_price", "painted_price", "use_cart_override"}
_CUSTOMER_FIELDS = {"customer_group_id"}
_DEALER_FIELDS = {"price_list_id"}
_CUSTOMER_GROUP_FIELDS = {"price_list_id"}
_PRICE_LIST_FIELDS = {"default_multiplier", "currency", "price_type", "is_active", "is_default"}

_DIRECT_PROJECT_MODELS = (
    CartProduct,
    CartProfileDeduction,
    CartSystem,
)
_PROJECT_SYSTEM_CHILD_MODELS = (
    CartSystemProfile,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemRemote,
)
_CATALOG_ITEM_TYPES = {
    Profile: "profile",
    GlassType: "glass",
    OtherMaterial: "other_material",
    Remote: "remote",
    Product: "product",
}


@dataclass
class PriceStaleInvalidationRequest:
    cart_ids: set[UUID] = field(default_factory=set)
    project_system_ids: set[UUID] = field(default_factory=set)
    remote_optimization_system_variant_ids: set[UUID] = field(default_factory=set)
    customer_ids: set[UUID] = field(default_factory=set)
    customer_group_ids: set[UUID] = field(default_factory=set)
    dealer_ids: set[UUID] = field(default_factory=set)
    catalog_items: set[tuple[str, UUID]] = field(default_factory=set)
    product_variant_ids: set[UUID] = field(default_factory=set)
    price_list_ids: set[UUID] = field(default_factory=set)
    mark_all: bool = False

    def is_empty(self) -> bool:
        return not any(
            (
                self.cart_ids,
                self.project_system_ids,
                self.remote_optimization_system_variant_ids,
                self.customer_ids,
                self.customer_group_ids,
                self.dealer_ids,
                self.catalog_items,
                self.product_variant_ids,
                self.price_list_ids,
                self.mark_all,
            )
        )


def _request_for(session: OrmSession) -> PriceStaleInvalidationRequest:
    request = session.info.get(_REQUEST_KEY)
    if request is None:
        request = PriceStaleInvalidationRequest()
        session.info[_REQUEST_KEY] = request
    return request


def _has_changes(instance, fields: Iterable[str]) -> bool:
    state = inspect(instance)
    for field_name in fields:
        if field_name in state.attrs and state.attrs[field_name].history.has_changes():
            return True
    return False


def _iter_changed_instances(session: OrmSession):
    seen: set[int] = set()
    for collection in (session.new, session.dirty, session.deleted):
        for instance in collection:
            marker = id(instance)
            if marker in seen:
                continue
            seen.add(marker)
            if instance in session.dirty and not session.is_modified(instance, include_collections=False):
                continue
            yield instance


def _project_id_from_instance(instance) -> UUID | None:
    cart_id = getattr(instance, "cart_id", None)
    if cart_id is not None:
        return cart_id
    cart = getattr(instance, "cart", None)
    if cart is not None:
        return getattr(cart, "id", None)
    return None


def _project_system_id_from_instance(instance) -> UUID | None:
    cart_system_id = getattr(instance, "cart_system_id", None)
    if cart_system_id is not None:
        return cart_system_id
    project_system = getattr(instance, "project_system", None)
    if project_system is not None:
        return getattr(project_system, "id", None)
    return None


def _project_id_from_project_system_instance(instance) -> UUID | None:
    project_system = getattr(instance, "project_system", None)
    if project_system is not None:
        return getattr(project_system, "cart_id", None)
    return None


def _collect_project_content_invalidation(
    session: OrmSession,
    request: PriceStaleInvalidationRequest,
    instance,
) -> bool:
    if isinstance(instance, Cart):
        if _has_changes(instance, _PROJECT_FIELDS):
            request.cart_ids.add(instance.id)
        return True

    if isinstance(instance, _DIRECT_PROJECT_MODELS):
        cart_id = _project_id_from_instance(instance)
        if cart_id is not None:
            request.cart_ids.add(cart_id)
        return True

    if isinstance(instance, _PROJECT_SYSTEM_CHILD_MODELS):
        cart_id = _project_id_from_project_system_instance(instance)
        if cart_id is not None:
            request.cart_ids.add(cart_id)
            return True
        cart_system_id = _project_system_id_from_instance(instance)
        if cart_system_id is not None:
            request.project_system_ids.add(cart_system_id)
        return True

    return False


def _collect_pricing_dependency_invalidation(
    session: OrmSession,
    request: PriceStaleInvalidationRequest,
    instance,
) -> bool:
    if isinstance(instance, SystemRemoteTemplate):
        state = inspect(instance)
        history = state.attrs.system_variant_id.history if "system_variant_id" in state.attrs else None
        if history is not None:
            for system_variant_id in [*history.added, *history.deleted]:
                if system_variant_id is not None:
                    request.remote_optimization_system_variant_ids.add(system_variant_id)
        system_variant_id = getattr(instance, "system_variant_id", None)
        if system_variant_id is not None:
            request.remote_optimization_system_variant_ids.add(system_variant_id)
        return True

    if isinstance(instance, Customer):
        if instance in session.deleted:
            request.cart_ids.update(
                cart_pricing.draft_project_ids_for_customer(session, customer_id=instance.id)
            )
            return True
        if instance in session.new or _has_changes(instance, _CUSTOMER_FIELDS):
            request.customer_ids.add(instance.id)
        return True

    if isinstance(instance, CustomerGroup):
        if instance in session.deleted:
            request.cart_ids.update(
                cart_pricing.draft_project_ids_for_customer_group(
                    session,
                    customer_group_id=instance.id,
                )
            )
            return True
        if instance in session.new or _has_changes(instance, _CUSTOMER_GROUP_FIELDS):
            request.customer_group_ids.add(instance.id)
        return True

    if isinstance(instance, AppUser):
        if getattr(instance, "role", None) != "dealer":
            return True
        if instance in session.new or instance in session.deleted or _has_changes(instance, _DEALER_FIELDS):
            request.dealer_ids.add(instance.id)
        return True

    if isinstance(instance, PriceList):
        if instance in session.deleted:
            request.mark_all = True
            return True
        if instance in session.new:
            if bool(getattr(instance, "is_default", False)):
                request.mark_all = True
            return True
        if _has_changes(instance, {"is_default", "is_active"}):
            request.mark_all = True
            return True
        if _has_changes(instance, _PRICE_LIST_FIELDS - {"is_default", "is_active"}):
            request.price_list_ids.add(instance.id)
        return True

    if isinstance(instance, PriceListItem):
        request.price_list_ids.add(instance.price_list_id)
        return True

    if isinstance(instance, ProductVariant):
        request.product_variant_ids.add(instance.id)
        return True

    for model_cls, item_type in _CATALOG_ITEM_TYPES.items():
        if isinstance(instance, model_cls):
            request.catalog_items.add((item_type, instance.id))
            return True

    return False


def _resolve_project_ids(session: OrmSession, request: PriceStaleInvalidationRequest) -> list[UUID]:
    cart_ids = set(request.cart_ids)
    if request.project_system_ids:
        rows = (
            session.query(CartSystem.cart_id)
            .filter(CartSystem.id.in_(request.project_system_ids))
            .all()
        )
        cart_ids.update(cart_id for (cart_id,) in rows if cart_id is not None)

    for customer_id in request.customer_ids:
        cart_ids.update(cart_pricing.draft_project_ids_for_customer(session, customer_id=customer_id))
    for customer_group_id in request.customer_group_ids:
        cart_ids.update(
            cart_pricing.draft_project_ids_for_customer_group(
                session,
                customer_group_id=customer_group_id,
            )
        )
    for dealer_id in request.dealer_ids:
        cart_ids.update(cart_pricing.draft_project_ids_for_dealer(session, dealer_id=dealer_id))
    for item_type, item_id in request.catalog_items:
        cart_ids.update(
            cart_pricing.draft_project_ids_for_catalog_item(
                session,
                item_type=item_type,
                item_id=item_id,
            )
        )
    for product_variant_id in request.product_variant_ids:
        cart_ids.update(
            cart_pricing.draft_project_ids_for_product_variant(
                session,
                product_variant_id=product_variant_id,
            )
        )
    for price_list_id in request.price_list_ids:
        cart_ids.update(
            cart_pricing.draft_project_ids_for_effective_price_list(
                session,
                price_list_id=price_list_id,
            )
        )

    return list(dict.fromkeys(cart_ids))


@event.listens_for(OrmSession, "before_flush")
def collect_price_stale_invalidations(session: OrmSession, flush_context, instances) -> None:
    _ = flush_context, instances
    if cart_pricing.is_price_stale_tracking_suspended(session):
        session.info.pop(_REQUEST_KEY, None)
        return

    request = _request_for(session)
    for instance in _iter_changed_instances(session):
        if _collect_project_content_invalidation(session, request, instance):
            continue
        _collect_pricing_dependency_invalidation(session, request, instance)

    if request.is_empty():
        session.info.pop(_REQUEST_KEY, None)


@event.listens_for(OrmSession, "after_flush_postexec")
def apply_price_stale_invalidations(session: OrmSession, flush_context) -> None:
    _ = flush_context
    if cart_pricing.is_price_stale_tracking_suspended(session):
        session.info.pop(_REQUEST_KEY, None)
        return

    request = session.info.pop(_REQUEST_KEY, None)
    if request is None or request.is_empty():
        return

    if request.remote_optimization_system_variant_ids:
        remote_opt_project_ids = [
            cart_id
            for (cart_id,) in session.query(CartSystem.cart_id)
            .filter(CartSystem.system_variant_id.in_(request.remote_optimization_system_variant_ids))
            .all()
            if cart_id is not None
        ]
        if remote_opt_project_ids:
            session.query(CartOptimization).filter(
                CartOptimization.cart_id.in_(remote_opt_project_ids),
                CartOptimization.optimization_type == "remote",
                CartOptimization.status == "current",
            ).update({"status": "stale"}, synchronize_session=False)

    if request.mark_all:
        cart_pricing.mark_all_draft_projects_price_stale(session, flush=False)
        return

    cart_ids = _resolve_project_ids(session, request)
    if cart_ids:
        cart_pricing.mark_projects_price_stale_by_ids(
            session,
            cart_ids=cart_ids,
            flush=False,
        )


def _touch_impacted_projects(
    db: OrmSession,
    *,
    cart_ids: list[UUID],
) -> int:
    normalized_ids = list(dict.fromkeys(cart_ids))
    if not normalized_ids:
        return 0

    projects = (
        db.query(Cart)
        .filter(
            Cart.id.in_(normalized_ids),
            Cart.is_teklif == True,  # noqa: E712
        )
        .all()
    )
    for cart in projects:
        cart.price_stale = True
        cart.cart_revision = int(getattr(cart, "cart_revision", 0) or 0) + 1
        db.add(cart)
    return len(projects)


def mark_project_content_changed(
    db: OrmSession,
    *,
    cart_id: UUID,
    commit: bool = False,
) -> bool:
    touched = _touch_impacted_projects(db, cart_ids=[cart_id])
    if not touched:
        return False
    if commit:
        db.commit()
    else:
        db.flush()
    return True


def mark_project_systems_auto_removed_for_reason(
    db: OrmSession,
    *,
    project_system_ids: list[UUID],
    reason_code: str,
    commit: bool = False,
) -> int:
    normalized_ids = list(dict.fromkeys(project_system_ids))
    if not normalized_ids:
        return 0

    with cart_pricing.suspend_price_stale_tracking(db):
        rows = (
            db.query(CartSystem)
            .join(Cart, Cart.id == CartSystem.cart_id)
            .filter(
                CartSystem.id.in_(normalized_ids),
                Cart.is_teklif == True,  # noqa: E712
            )
            .all()
        )
        if not rows:
            return 0

        cart_ids: list[UUID] = []
        resolved_ids: list[UUID] = []
        for row in rows:
            if (
                str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
                and str(getattr(row, "invalidation_reason_code", "") or "") == reason_code
            ):
                continue
            row.resolution_state = "auto_removed"
            row.invalidation_reason_code = reason_code
            cart_ids.append(row.cart_id)
            resolved_ids.append(row.id)
            db.add(row)

        if not resolved_ids:
            return 0

        child_updates = (
            (CartSystemProfile, "is_cart_active"),
            (CartSystemGlass, "is_cart_active"),
            (CartSystemMaterial, "is_cart_active"),
            (CartSystemRemote, "is_cart_active"),
        )
        for model, field_name in child_updates:
            (
                db.query(model)
                .filter(model.cart_system_id.in_(resolved_ids))
                .update({field_name: False}, synchronize_session=False)
            )

        _touch_impacted_projects(db, cart_ids=cart_ids)
        if commit:
            db.commit()
        else:
            db.flush()
        return len(resolved_ids)


def mark_impacted_rows_stale(
    *,
    db: OrmSession,
    cart_id: UUID,
    impacted_nodes,
    actor=None,
    commit: bool = False,
) -> dict[str, int]:
    _ = actor
    normalized_nodes: dict[UUID, str] = {}
    for item in impacted_nodes or ():
        lineage_node_id = getattr(item, "lineage_node_id", None)
        reason_code = str(getattr(item, "impact_reason_code", "") or "")
        if lineage_node_id is None or not reason_code:
            continue
        normalized_nodes[lineage_node_id] = reason_code

    if not normalized_nodes:
        return {"project_system_rows": 0, "project_product_rows": 0}

    with cart_pricing.suspend_price_stale_tracking(db):
        cart = (
            db.query(Cart)
            .filter(
                Cart.id == cart_id,
                Cart.is_teklif == True,  # noqa: E712
            )
            .first()
        )
        if cart is None:
            return {"project_system_rows": 0, "project_product_rows": 0}

        project_system_rows = (
            db.query(CartSystem)
            .filter(
                CartSystem.cart_id == cart_id,
                (
                    CartSystem.lineage_node_id.in_(list(normalized_nodes))
                    | CartSystem.effective_cart_selection_target_lineage_node_id.in_(list(normalized_nodes))
                ),
            )
            .all()
        )

        changed_project_system_ids: list[UUID] = []
        child_updates = (
            (CartSystemProfile, "is_cart_active"),
            (CartSystemGlass, "is_cart_active"),
            (CartSystemMaterial, "is_cart_active"),
            (CartSystemRemote, "is_cart_active"),
        )
        for row in project_system_rows:
            effective_target_id = getattr(row, "effective_cart_selection_target_lineage_node_id", None)
            lineage_node_id = getattr(row, "lineage_node_id", None)
            reason_code = normalized_nodes.get(effective_target_id) or normalized_nodes.get(lineage_node_id)
            if not reason_code:
                continue
            if (
                str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
                and str(getattr(row, "invalidation_reason_code", "") or "") == reason_code
            ):
                continue
            row.resolution_state = "auto_removed"
            row.invalidation_reason_code = reason_code
            db.add(row)
            changed_project_system_ids.append(row.id)

        if changed_project_system_ids:
            for model, field_name in child_updates:
                (
                    db.query(model)
                    .filter(model.cart_system_id.in_(changed_project_system_ids))
                    .update({field_name: False}, synchronize_session=False)
                )

        project_product_rows = (
            db.query(CartProduct)
            .filter(
                CartProduct.cart_id == cart_id,
                CartProduct.provenance_lineage_node_id.in_(list(normalized_nodes)),
            )
            .all()
        )
        changed_project_product_ids: list[UUID] = []
        for row in project_product_rows:
            reason_code = normalized_nodes.get(getattr(row, "provenance_lineage_node_id", None))
            if not reason_code:
                continue
            if (
                bool(getattr(row, "is_active", True)) is False
                and str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
                and str(getattr(row, "invalidation_reason_code", "") or "") == reason_code
            ):
                continue
            row.is_active = False
            row.resolution_state = "auto_removed"
            row.invalidation_reason_code = reason_code
            db.add(row)
            changed_project_product_ids.append(row.id)

        if not changed_project_system_ids and not changed_project_product_ids:
            return {"project_system_rows": 0, "project_product_rows": 0}

        _touch_impacted_projects(db, cart_ids=[cart_id])
        if commit:
            db.commit()
        else:
            db.flush()
        return {
            "project_system_rows": len(changed_project_system_ids),
            "project_product_rows": len(changed_project_product_ids),
        }


def mark_project_products_auto_removed_for_deleted_product(
    db: OrmSession,
    *,
    reason_code: str,
    product_id: UUID | None = None,
    product_variant_id: UUID | None = None,
    commit: bool = False,
) -> int:
    if product_id is None and product_variant_id is None:
        raise ValueError("product_id or product_variant_id is required")

    with cart_pricing.suspend_price_stale_tracking(db):
        query = (
            db.query(CartProduct)
            .join(Cart, Cart.id == CartProduct.cart_id)
            .filter(Cart.is_teklif == True)  # noqa: E712
        )
        if product_variant_id is not None:
            query = query.filter(CartProduct.product_variant_id == product_variant_id)
        else:
            query = query.filter(CartProduct.product_id == product_id)

        rows = query.all()
        if not rows:
            return 0

        cart_ids: list[UUID] = []
        for row in rows:
            if (
                bool(getattr(row, "is_active", True)) is False
                and str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
                and str(getattr(row, "invalidation_reason_code", "") or "") == reason_code
            ):
                continue
            row.is_active = False
            row.resolution_state = "auto_removed"
            row.invalidation_reason_code = reason_code
            cart_ids.append(row.cart_id)
            db.add(row)

        if not cart_ids:
            return 0

        _touch_impacted_projects(db, cart_ids=cart_ids)
        if commit:
            db.commit()
        else:
            db.flush()
        return len(cart_ids)
