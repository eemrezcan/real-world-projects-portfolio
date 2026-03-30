from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.crud import order_version as order_version_crud
from app.crud import cart_product as project_product_crud
from app.crud.cart import get_project_requirements_detailed
from app.crud.order_pricing_snapshot import build_generated_pricing_snapshot_payload
from app.crud.order_pricing_snapshot import get_latest_pricing_snapshot
from app.models.customer import Customer
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_folder import CartFolder
from app.models.cart_product import CartProduct
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.system import System, SystemVariant
from app.schemas.cart import (
    DealerInclusionSelectableItemOut,
    DealerOrderCartDetailOut,
    DealerCartDetailOut,
    DealerSystemCompositionSummaryOut,
    DealerSystemInclusionOptionsOut,
    DealerSystemInclusionSelectableItemsOut,
    DealerSystemLabelsOut,
    DealerSystemPriceSummaryOut,
    DealerSystemReadinessFlagsOut,
    DealerSystemSummaryOut,
    InclusionCategories,
    CartDetailOut,
    CartOut,
)
from app.services import dealer_inclusion_contract


def _attach_customer_name(db: Session, proj: Cart) -> None:
    cust_name = None
    company_name = None
    folder_name = None
    if getattr(proj, "customer_id", None):
        cust = db.query(Customer).filter(Customer.id == proj.customer_id).first()
        cust_name = getattr(cust, "name", None)
        company_name = getattr(cust, "company_name", None)
    if getattr(proj, "folder_id", None):
        folder = (
            db.query(CartFolder)
            .filter(
                CartFolder.id == proj.folder_id,
                CartFolder.created_by == proj.created_by,
                CartFolder.is_active == True,  # noqa: E712
            )
            .first()
        )
        folder_name = getattr(folder, "name", None)
    setattr(proj, "customer_name", cust_name or "")
    setattr(proj, "company_name", company_name or "")
    setattr(proj, "folder_name", folder_name)


def _project_content_last_changed_at(db: Session, *, cart_id: UUID, cart: Cart) -> datetime | None:
    timestamps: list[datetime] = []
    if getattr(cart, "updated_at", None) is not None:
        timestamps.append(cart.updated_at)

    direct_models = (
        CartProduct,
        CartProfileDeduction,
    )
    for model in direct_models:
        latest = db.query(func.max(model.updated_at)).filter(model.cart_id == cart_id).scalar()
        if latest is not None:
            timestamps.append(latest)

    system_models = (
        CartSystem,
        CartSystemProfile,
        CartSystemGlass,
        CartSystemMaterial,
        CartSystemRemote,
    )
    for model in system_models:
        if model is CartSystem:
            latest = db.query(func.max(CartSystem.updated_at)).filter(CartSystem.cart_id == cart_id).scalar()
        else:
            latest = (
                db.query(func.max(model.updated_at))
                .join(CartSystem, model.cart_system_id == CartSystem.id)
                .filter(CartSystem.cart_id == cart_id)
                .scalar()
            )
        if latest is not None:
            timestamps.append(latest)

    if not timestamps:
        return None
    return max(timestamps)


def _attach_project_pricing_state(db: Session, proj: Cart) -> None:
    latest_snapshot = get_latest_pricing_snapshot(db, cart_id=proj.id)
    snapshot_created_at = getattr(latest_snapshot, "created_at", None)
    content_last_changed_at = _project_content_last_changed_at(db, cart_id=proj.id, cart=proj)

    pricing_is_stale = bool(getattr(proj, "price_stale", False))
    pricing_stale_since = None
    if pricing_is_stale:
        pricing_stale_since = content_last_changed_at or getattr(proj, "updated_at", None)
    if not bool(getattr(proj, "is_teklif", True)):
        if latest_snapshot is None:
            pricing_is_stale = True
            pricing_stale_since = pricing_stale_since or content_last_changed_at or getattr(proj, "updated_at", None)
        elif content_last_changed_at is not None and snapshot_created_at is not None and content_last_changed_at > snapshot_created_at:
            pricing_is_stale = True
            pricing_stale_since = pricing_stale_since or content_last_changed_at

    setattr(proj, "pricing_snapshot_created_at", snapshot_created_at)
    setattr(proj, "pricing_is_stale", pricing_is_stale)
    setattr(proj, "pricing_stale_since", pricing_stale_since)


def build_project_out(db: Session, proj: Cart) -> CartOut:
    _attach_customer_name(db, proj)
    _attach_project_pricing_state(db, proj)
    return CartOut.from_orm(proj)


def build_project_detail_out(db: Session, proj: Cart) -> CartDetailOut:
    product_payload = project_product_crud.get_project_products(db, proj.id)
    base_payload = build_project_out(db, proj).dict()
    return CartDetailOut(
        **base_payload,
        products=product_payload.items,
        products_total=product_payload.total_price,
    )


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _system_price_summary_by_id(
    db: Session,
    *,
    cart_id: UUID,
) -> dict[UUID, DealerSystemPriceSummaryOut]:
    try:
        payload = build_generated_pricing_snapshot_payload(db, cart_id=cart_id)
    except ValueError:
        return {}

    totals: dict[UUID, Decimal] = {}
    currencies: dict[UUID, str] = {}
    for row in payload.rows:
        if row.get("type") != "system":
            continue
        raw_project_system_id = row.get("cart_system_id")
        if raw_project_system_id in (None, ""):
            continue
        try:
            cart_system_id = UUID(str(raw_project_system_id))
        except (TypeError, ValueError):
            continue
        totals[cart_system_id] = totals.get(cart_system_id, Decimal("0")) + _to_decimal(
            row.get("total_price")
        )
        currencies[cart_system_id] = str(row.get("price_currency") or "TRY")

    return {
        cart_system_id: DealerSystemPriceSummaryOut(
            currency=currencies.get(cart_system_id, "TRY"),
            line_total=total,
        )
        for cart_system_id, total in totals.items()
    }


def _active_item_count(items: list[Any]) -> int:
    return sum(1 for item in items if bool(getattr(item, "is_cart_active", True)))


def _load_dealer_project_system_rows(
    db: Session,
    *,
    cart_id: UUID,
) -> list[tuple[CartSystem, SystemVariant, System]]:
    return (
        db.query(CartSystem, SystemVariant, System)
        .join(SystemVariant, SystemVariant.id == CartSystem.system_variant_id)
        .join(System, System.id == SystemVariant.system_id)
        .options(
            selectinload(CartSystem.profiles).selectinload(CartSystemProfile.profile),
            selectinload(CartSystem.glasses).selectinload(CartSystemGlass.glass_type),
            selectinload(CartSystem.materials).selectinload(CartSystemMaterial.material),
            selectinload(CartSystem.remotes).selectinload(CartSystemRemote.remote),
        )
        .filter(CartSystem.cart_id == cart_id)
        .order_by(CartSystem.created_at.desc(), CartSystem.id.desc())
        .all()
    )


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _is_item_stock_fresh(*, synced_at: datetime | None, updated_at: datetime | None) -> bool:
    synced_utc = _as_utc(synced_at)
    updated_utc = _as_utc(updated_at)
    if synced_utc is None or updated_utc is None:
        return False
    return updated_utc <= synced_utc


def _system_stock_is_fresh(
    *,
    system_row: CartSystem,
    synced_at: datetime | None,
) -> bool:
    active_rows = [
        *[row for row in (getattr(system_row, "profiles", []) or []) if bool(getattr(row, "is_cart_active", True))],
        *[row for row in (getattr(system_row, "glasses", []) or []) if bool(getattr(row, "is_cart_active", True))],
        *[row for row in (getattr(system_row, "materials", []) or []) if bool(getattr(row, "is_cart_active", True))],
        *[row for row in (getattr(system_row, "remotes", []) or []) if bool(getattr(row, "is_cart_active", True))],
    ]
    if active_rows:
        return all(
            _is_item_stock_fresh(
                synced_at=synced_at,
                updated_at=getattr(row, "updated_at", None),
            )
            for row in active_rows
        )
    return _is_item_stock_fresh(
        synced_at=synced_at,
        updated_at=getattr(system_row, "updated_at", None),
    )


def _system_inclusion_option_label(*, category: str, item: Any) -> str:
    if category == "profiles":
        return str(getattr(getattr(item, "profile", None), "profil_isim", "") or "Profil")
    if category == "glass":
        return str(getattr(getattr(item, "glass_type", None), "cam_isim", "") or "Cam")
    if category == "materials":
        base_label = str(
            getattr(getattr(item, "material", None), "diger_malzeme_isim", "") or "Malzeme"
        )
        variant_key = str(getattr(item, "variant_key", "") or "").strip()
        if variant_key:
            return f"{base_label} ({variant_key})"
        return base_label
    if category == "remotes":
        return str(getattr(getattr(item, "remote", None), "kumanda_isim", "") or "Kumanda")
    return "Kalem"


def _build_inclusion_option_items(
    *,
    category: str,
    items: list[Any],
) -> list[DealerInclusionSelectableItemOut]:
    grouped: dict[str, dict[str, int]] = {}
    for item in items or []:
        label = _system_inclusion_option_label(category=category, item=item)
        bucket = grouped.setdefault(label, {"total_count": 0, "included_count": 0})
        bucket["total_count"] += 1
        if bool(getattr(item, "is_cart_active", True)):
            bucket["included_count"] += 1
    return [
        DealerInclusionSelectableItemOut(
            label=label,
            total_count=counts["total_count"],
            included_count=counts["included_count"],
            selection_tokens=[],
            excluded_tokens=[],
        )
        for label, counts in sorted(grouped.items(), key=lambda row: row[0].lower())
    ]


def _build_dealer_system_summary(
    system_row: Any,
    *,
    db: Session | None = None,
    system_name: str | None = None,
    variant_name: str | None = None,
    price_summary: DealerSystemPriceSummaryOut,
    price_stale: bool,
    pricing_is_stale: bool,
    stock_synced_at: datetime | None = None,
) -> DealerSystemSummaryOut:
    if db is not None:
        inclusion_config = dealer_inclusion_contract.build_dealer_inclusion_config_out(
            db,
            system_variant_id=system_row.system_variant_id,
            inclusion_config=getattr(system_row, "inclusion_config", None),
        )
        inclusion_options = dealer_inclusion_contract.build_dealer_inclusion_options_out(
            db,
            system_variant_id=system_row.system_variant_id,
            inclusion_config=getattr(system_row, "inclusion_config", None),
        )
    else:
        inclusion_config = getattr(system_row, "inclusion_config", None)
        raw_inclusion_config = getattr(system_row, "inclusion_config", None) or {}
        raw_categories = dict(
            getattr(raw_inclusion_config, "categories", None)
            or raw_inclusion_config.get("categories")
            or {}
        )
        inclusion_options = DealerSystemInclusionOptionsOut(
            categories=InclusionCategories.parse_obj(raw_categories or {}),
            selectable_items=DealerSystemInclusionSelectableItemsOut(
                profiles=_build_inclusion_option_items(
                    category="profiles",
                    items=list(getattr(system_row, "profiles", []) or []),
                ),
                glass=_build_inclusion_option_items(
                    category="glass",
                    items=list(getattr(system_row, "glasses", []) or []),
                ),
                materials=_build_inclusion_option_items(
                    category="materials",
                    items=list(getattr(system_row, "materials", []) or []),
                ),
                remotes=_build_inclusion_option_items(
                    category="remotes",
                    items=list(getattr(system_row, "remotes", []) or []),
                ),
            ),
        )

    return DealerSystemSummaryOut(
        cart_system_id=getattr(system_row, "cart_system_id", None) or getattr(system_row, "id"),
        system_variant_id=getattr(system_row, "system_variant_id"),
        labels=DealerSystemLabelsOut(
            system=str(system_name or getattr(getattr(system_row, "system", None), "name", "") or ""),
            variant=str(variant_name or getattr(system_row, "name", "") or ""),
        ),
        width_mm=float(system_row.width_mm),
        height_mm=float(system_row.height_mm),
        quantity=int(system_row.quantity),
        variable_values=dict(getattr(system_row, "variable_values", {}) or {}),
        inclusion_config=inclusion_config,
        inclusion_options=inclusion_options,
        composition_summary=DealerSystemCompositionSummaryOut(
            profiles_total=len(getattr(system_row, "profiles", []) or []),
            profiles_active=_active_item_count(getattr(system_row, "profiles", []) or []),
            glasses_total=len(getattr(system_row, "glasses", []) or []),
            glasses_active=_active_item_count(getattr(system_row, "glasses", []) or []),
            materials_total=len(getattr(system_row, "materials", []) or []),
            materials_active=_active_item_count(getattr(system_row, "materials", []) or []),
            remotes_total=len(getattr(system_row, "remotes", []) or []),
            remotes_active=_active_item_count(getattr(system_row, "remotes", []) or []),
        ),
        price_summary=price_summary,
        readiness_flags=DealerSystemReadinessFlagsOut(
            stock_is_fresh=_system_stock_is_fresh(
                system_row=system_row,
                synced_at=stock_synced_at,
            ),
            price_is_stale=bool(price_stale),
            pricing_is_stale=bool(pricing_is_stale),
        ),
    )


def build_dealer_project_detail_out(db: Session, proj: Cart) -> DealerCartDetailOut:
    product_payload = project_product_crud.get_dealer_project_products(db, proj.id)
    base_payload = build_project_out(db, proj)
    price_summary_by_system = _system_price_summary_by_id(db, cart_id=proj.id)
    stock_synced_at = getattr(proj, "stock_last_synced_at", None)

    systems = [
        _build_dealer_system_summary(
            system_row,
            db=db,
            system_name=str(getattr(system, "name", "") or ""),
            variant_name=str(getattr(variant, "name", "") or ""),
            price_summary=price_summary_by_system.get(
                system_row.id,
                DealerSystemPriceSummaryOut(),
            ),
            price_stale=bool(getattr(base_payload, "price_stale", False)),
            pricing_is_stale=bool(getattr(base_payload, "pricing_is_stale", False)),
            stock_synced_at=stock_synced_at,
        )
        for system_row, variant, system in _load_dealer_project_system_rows(db, cart_id=proj.id)
    ]
    return DealerCartDetailOut(
        **base_payload.dict(),
        systems=systems,
        products=product_payload.items,
        products_total=product_payload.total_price,
    )


def build_dealer_project_system_summary_out(
    db: Session,
    proj: Cart,
    *,
    cart_system_id: UUID,
) -> DealerSystemSummaryOut:
    base_payload = build_project_out(db, proj)
    price_summary_by_system = _system_price_summary_by_id(db, cart_id=proj.id)
    stock_synced_at = getattr(proj, "stock_last_synced_at", None)
    for system_row, variant, system in _load_dealer_project_system_rows(db, cart_id=proj.id):
        if system_row.id != cart_system_id:
            continue
        return _build_dealer_system_summary(
            system_row,
            db=db,
            system_name=str(getattr(system, "name", "") or ""),
            variant_name=str(getattr(variant, "name", "") or ""),
            price_summary=price_summary_by_system.get(system_row.id, DealerSystemPriceSummaryOut()),
            price_stale=bool(getattr(base_payload, "price_stale", False)),
            pricing_is_stale=bool(getattr(base_payload, "pricing_is_stale", False)),
            stock_synced_at=stock_synced_at,
        )
    raise ValueError("Cart system not found")


def _build_order_project_detail_payload(
    db: Session,
    proj: Cart,
    *,
    include_inactive: bool,
) -> dict[str, Any]:
    detail_payload = build_project_detail_out(db, proj).dict()
    requirements_payload = get_project_requirements_detailed(
        db,
        proj.id,
        include_inactive=include_inactive,
    ).dict()

    merged_payload: dict[str, Any] = dict(detail_payload)
    merged_payload.update(
        customer=requirements_payload.get("customer"),
        profile_color=requirements_payload.get("profile_color"),
        glass_color=requirements_payload.get("glass_color"),
        systems=requirements_payload.get("systems", []),
        extra_requirements=requirements_payload.get("extra_requirements", []),
        extra_profiles=requirements_payload.get("extra_profiles", []),
        extra_glasses=requirements_payload.get("extra_glasses", []),
        extra_remotes=requirements_payload.get("extra_remotes", []),
        stok_guncel=requirements_payload.get("stok_guncel", False),
        stok_son_guncelleme_tarihi=requirements_payload.get("stok_son_guncelleme_tarihi"),
    )
    return merged_payload


def build_order_project_detail_out(
    db: Session,
    proj: Cart,
    *,
    include_inactive: bool = False,
) -> DealerOrderCartDetailOut:
    return DealerOrderCartDetailOut(
        **_build_order_project_detail_payload(
            db,
            proj,
            include_inactive=include_inactive,
        )
    )


def build_dealer_order_project_detail_out(db: Session, proj: Cart) -> DealerOrderCartDetailOut:
    return build_order_project_detail_out(db, proj, include_inactive=False)


def build_admin_order_project_detail_out(db: Session, proj: Cart) -> DealerOrderCartDetailOut:
    return build_order_project_detail_out(db, proj, include_inactive=True)


def build_snapshot_order_detail_payload(order_version: Any) -> dict[str, Any]:
    snapshot_data = dict(getattr(order_version, "snapshot_data", None) or {})
    items_snapshot = getattr(order_version, "items_snapshot", None)
    if not isinstance(items_snapshot, dict):
        raise ValueError("Frozen order snapshot payload is unavailable")

    snapshot_version_id = order_version_crud.get_snapshot_version_id(order_version)
    if snapshot_version_id in (None, ""):
        raise ValueError("Frozen order snapshot version id is unavailable")

    raw_revision = snapshot_data.get("source_cart_revision")
    try:
        source_cart_revision = int(raw_revision) if raw_revision is not None else None
    except (TypeError, ValueError):
        source_cart_revision = None

    lineage_manifest = order_version_crud.normalize_lineage_manifest(
        getattr(order_version, "lineage_manifest", None)
    )

    return {
        "snapshot_version_id": snapshot_version_id,
        "source_cart_revision": source_cart_revision,
        "items_snapshot": items_snapshot,
        "pricing_snapshot": getattr(order_version, "pricing_snapshot", None),
        "lineage_manifest": lineage_manifest,
    }


def build_snapshot_order_admin_diagnostics(
    order_version: Any,
    *,
    reason_code_history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    detail_payload = build_snapshot_order_detail_payload(order_version)
    lineage_manifest = detail_payload.get("lineage_manifest") or {}
    return {
        "auto_removal_diagnostics": {
            "source_cart_revision": detail_payload.get("source_cart_revision"),
            "lineage_manifest": list(lineage_manifest.get("system_rows", []) or []),
        },
        "reason_code_history": list(reason_code_history or []),
    }
