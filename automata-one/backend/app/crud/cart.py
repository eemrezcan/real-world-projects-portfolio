# app/crud/cart.py

import ast
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
import math
from types import SimpleNamespace
from uuid import uuid4
from datetime import datetime, date, timezone
from uuid import UUID
from typing import List, Optional, Tuple, Any
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import and_, func, select
from app.models.system import SystemVariant, System
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.remote import Remote  # 🆕
from app.models.system_variant_profile_allowed_length import SystemVariantProfileAllowedLength
from app.models.system_variant_profile_allowed_length_setting import SystemVariantProfileAllowedLengthSetting
from app.models.cart_variant_profile_allowed_length import CartVariantProfileAllowedLength
from app.models.cart_variant_profile_allowed_length_setting import CartVariantProfileAllowedLengthSetting
from app.crud.other_material_variant import resolve_variant_price
from app.crud import product as product_crud
from app.crud import cart_product as project_product_crud
from app.crud.cart_code import issue_next_code_in_tx, get_or_create_default_rule
from app.crud.cart_code import assign_code_to_project_in_tx
from app.services.pricing import (
    get_effective_price_list,
    get_project_effective_price_pair,
    resolve_item_price_with_fx,
)
from sqlalchemy.exc import IntegrityError
from app.models.cart_code_rule import CartCodeRule
from app.models.color import Color
from app.models.cart_code_ledger import CartCodeLedger
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.cart_optimization import CartOptimization
from app.models.app_user import AppUser
from sqlalchemy.dialects.postgresql import insert as pg_insert
from app.services.other_materials import (
    get_default_active_other_material_variant,
    get_active_other_material_variant,
    hydrate_other_material_mode,
    inventory_uom_for_other_material,
    normalize_other_material_variant_key,
    resolve_other_material_mode,
)
from app.services.optimization_contract import (
    build_profile_engine_snapshot,
    resolve_other_material_engine_metadata,
    serialize_optimization_detail,
)
from app.services.cart_product_components import calculate_profile_total_weight_kg
from app.services.cart_pricing import suspend_price_stale_tracking
from app.services.lineage_resolution import bind_project_system_lineage


from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemProfile,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemRemote,
)
from app.models.customer import Customer
from app.models.cart_folder import CartFolder
from app.models.product import Product
from app.models.cart_product import CartProduct
from app.models.system_profile_template import SystemProfileTemplate
from app.models.system_glass_template   import SystemGlassTemplate
from app.models.system_material_template import SystemMaterialTemplate
from app.models.system_remote_template import SystemRemoteTemplate 

from app.schemas.cart import (
    CartCreate,
    CartUpdate,
    CartSystemsUpdate,
    SystemRequirement,
    InclusionConfig,
    ExtraRequirement,
    ExtraProfileIn,
    ExtraGlassIn,
    ExtraProfileDetailed,
    ExtraGlassDetailed,
    CartRequirementsDetailedOut,
    SystemInCartOut,
    ProfileInCartOut,
    GlassInCartOut,
    MaterialInCartOut,
    ExtraRemoteIn,           # 🆕
    ExtraRemoteDetailed,     # 🆕
    RemoteInCartOut,
    CartProfileAllowedLengthsIn,
    CartSystemMaterialVariantRowOut,
    OptimizationSaveIn,
)
from app.schemas.inventory import ProfileDeductionIn


LegacyExtraMaterial = CartProduct
LegacyExtraProfile = CartProduct
LegacyExtraGlass = CartProduct
LegacyExtraRemote = CartProduct


def _normalize_lengths_mm(values: List[int]) -> List[int]:
    normalized: List[int] = []
    for v in values:
        if isinstance(v, bool):
            raise ValueError("allowed_lengths_mm must be integers")
        if isinstance(v, float) and not v.is_integer():
            raise ValueError("allowed_lengths_mm must be integers")
        iv = int(v)
        if iv <= 0:
            raise ValueError("allowed_lengths_mm must be positive")
        normalized.append(iv)
    return sorted(set(normalized))


_DEFAULT_SYSTEM_INCLUSION_CATEGORIES = {
    "profiles": True,
    "glass": True,
    "materials": True,
    "remotes": True,
}


@dataclass(frozen=True)
class _TemplateLookup:
    by_template_id: dict[UUID, Any]
    by_source_id: dict[UUID, list[Any]]


@dataclass(frozen=True)
class _ExtraMaterialRequirementRow:
    id: UUID
    cart_id: UUID
    material_id: UUID
    count: int
    variant_key: str | None
    cut_length_mm: Decimal | None
    unit_price: Decimal | None
    price_currency: str | None
    fx_rate_to_try: Decimal | None


def _get_or_publish_component_product(
    db: Session,
    *,
    source_type: str,
    source_id: UUID,
) -> Product:
    row = product_crud.get_product_by_source(
        db,
        source_type=source_type,
        source_id=source_id,
    )
    if row is not None:
        return row
    return product_crud.publish_component_product(
        db,
        source_type=source_type,
        source_id=source_id,
    )


def _list_project_extra_material_rows(
    db: Session,
    *,
    cart_id: UUID,
) -> list[_ExtraMaterialRequirementRow]:
    rows = (
        db.query(CartProduct)
        .join(Product, Product.id == CartProduct.product_id)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.migrated_from_type == "extra_material",
            Product.source_type == "other_material",
        )
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc(), CartProduct.id.asc())
        .all()
    )
    items: list[_ExtraMaterialRequirementRow] = []
    for row in rows:
        metadata = getattr(row, "component_metadata", None) or {}
        items.append(
            _ExtraMaterialRequirementRow(
                id=row.id,
                cart_id=row.cart_id,
                material_id=row.product.source_id,
                count=int(row.quantity or 0),
                variant_key=normalize_other_material_variant_key(metadata.get("variant_key")) or None,
                cut_length_mm=(
                    Decimal(str(metadata.get("cut_length_mm")))
                    if metadata.get("cut_length_mm") is not None
                    else None
                ),
                unit_price=(Decimal(str(row.unit_price)) if row.unit_price is not None else None),
                price_currency=row.price_currency,
                fx_rate_to_try=(Decimal(str(row.fx_rate_to_try)) if row.fx_rate_to_try is not None else None),
            )
        )
    return items


def normalize_project_system_inclusion_config(value: Any) -> Optional[dict[str, Any]]:
    if value in (None, "", {}):
        return None
    if isinstance(value, InclusionConfig):
        payload = value
    else:
        payload = InclusionConfig.parse_obj(value)
    data = jsonable_encoder(payload)
    data["excluded_items"] = list(dict.fromkeys(str(item) for item in (data.get("excluded_items") or [])))
    return data


def _resolve_project_system_inclusion_state(
    value: Any,
) -> tuple[dict[str, bool], set[str], Optional[dict[str, Any]]]:
    normalized = normalize_project_system_inclusion_config(value)
    if normalized is None:
        return dict(_DEFAULT_SYSTEM_INCLUSION_CATEGORIES), set(), None

    categories = dict(_DEFAULT_SYSTEM_INCLUSION_CATEGORIES)
    categories.update(
        {
            key: bool(raw)
            for key, raw in dict(normalized.get("categories") or {}).items()
            if key in _DEFAULT_SYSTEM_INCLUSION_CATEGORIES
        }
    )
    excluded_items = {str(item) for item in (normalized.get("excluded_items") or [])}
    return categories, excluded_items, normalized


def _load_system_variant_template_maps(
    db: Session,
    *,
    system_variant_id: UUID,
) -> tuple[_TemplateLookup, _TemplateLookup, _TemplateLookup, _TemplateLookup]:
    def _build_lookup(rows: list[Any], *, source_attr: str) -> _TemplateLookup:
        by_template_id: dict[UUID, Any] = {}
        by_source_id: dict[UUID, list[Any]] = defaultdict(list)
        for row in rows:
            by_template_id[row.id] = row
            source_id = getattr(row, source_attr, None)
            if source_id is not None:
                by_source_id[source_id].append(row)
        return _TemplateLookup(
            by_template_id=by_template_id,
            by_source_id={key: value for key, value in by_source_id.items()},
        )

    profile_rows = (
        db.query(SystemProfileTemplate)
        .filter(SystemProfileTemplate.system_variant_id == system_variant_id)
        .all()
    )
    glass_rows = (
        db.query(SystemGlassTemplate)
        .filter(SystemGlassTemplate.system_variant_id == system_variant_id)
        .all()
    )
    material_rows = (
        db.query(SystemMaterialTemplate)
        .filter(SystemMaterialTemplate.system_variant_id == system_variant_id)
        .all()
    )
    remote_rows = (
        db.query(SystemRemoteTemplate)
        .filter(SystemRemoteTemplate.system_variant_id == system_variant_id)
        .all()
    )
    return (
        _build_lookup(profile_rows, source_attr="profile_id"),
        _build_lookup(glass_rows, source_attr="glass_type_id"),
        _build_lookup(material_rows, source_attr="material_id"),
        _build_lookup(remote_rows, source_attr="remote_id"),
    )


def _validate_project_system_excluded_items(
    *,
    excluded_items: set[str],
    template_lookups: tuple[_TemplateLookup, _TemplateLookup, _TemplateLookup, _TemplateLookup],
) -> None:
    if not excluded_items:
        return
    allowed_template_ids = {
        str(template_id)
        for lookup in template_lookups
        for template_id in lookup.by_template_id.keys()
    }
    invalid_items = sorted(item for item in excluded_items if item not in allowed_template_ids)
    if invalid_items:
        raise ValueError("inclusion_config.excluded_items must belong to the selected system template universe")


def _resolve_template_from_lookup(
    *,
    lookup: _TemplateLookup,
    source_id: UUID,
    source_attr: str,
    template_id: UUID | None,
    order_index: int | None,
    category_label: str,
) -> Any:
    if template_id is not None:
        template = lookup.by_template_id.get(template_id)
        if template is None:
            raise ValueError(f"{category_label}.template_id does not belong to the selected system variant")
        if getattr(template, source_attr, None) != source_id:
            raise ValueError(f"{category_label}.template_id does not match the selected source item")
        return template

    candidates = list(lookup.by_source_id.get(source_id) or [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if order_index is not None:
        order_matches = [row for row in candidates if getattr(row, "order_index", None) == order_index]
        if len(order_matches) == 1:
            return order_matches[0]
    raise ValueError(
        f"{category_label}.template_id is required because this system variant has multiple templates for the same source item"
    )


def _resolve_existing_template_from_lookup(
    *,
    lookup: _TemplateLookup,
    source_id: UUID,
    source_attr: str,
    template_id: UUID | None,
    order_index: int | None,
) -> Any:
    if template_id is not None:
        return lookup.by_template_id.get(template_id)
    candidates = list(lookup.by_source_id.get(source_id) or [])
    if not candidates:
        return None
    if len(candidates) == 1:
        return candidates[0]
    if order_index is not None:
        order_matches = [row for row in candidates if getattr(row, "order_index", None) == order_index]
        if len(order_matches) == 1:
            return order_matches[0]
    return None


def _is_project_system_item_included(
    *,
    category: str,
    template: Any,
    categories: dict[str, bool],
    excluded_items: set[str],
) -> bool:
    if not categories.get(category, True):
        return False
    template_id = getattr(template, "id", None)
    if template_id is not None and str(template_id) in excluded_items:
        return False
    return True


def _normalize_profile_variant_key(value: object) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        return cleaned
    try:
        numeric = Decimal(cleaned)
    except Exception:
        return cleaned
    if numeric == numeric.to_integral_value():
        return str(int(numeric))
    return cleaned


def validate_profile_cut_count_non_negative(cut_count: Any, context_path: str) -> int:
    if isinstance(cut_count, bool):
        raise ValueError(f"{context_path}.cut_count must be an integer")
    if isinstance(cut_count, float) and not cut_count.is_integer():
        raise ValueError(f"{context_path}.cut_count must be an integer")
    try:
        normalized = int(cut_count)
    except (TypeError, ValueError):
        raise ValueError(f"{context_path}.cut_count must be an integer")
    if normalized < 0:
        raise ValueError(f"{context_path}.cut_count must be non-negative")
    return normalized


_TEMPLATE_FORMULA_FUNCTIONS = {
    "abs": abs,
    "ceil": math.ceil,
    "floor": math.floor,
    "max": max,
    "min": min,
    "round": round,
}


def _template_pdf_payload(template: Any) -> dict[str, bool]:
    return {
        "camCiktisi": bool(getattr(template, "cam_ciktisi", True)),
        "profilAksesuarCiktisi": bool(getattr(template, "profil_aksesuar_ciktisi", True)),
        "boyaCiktisi": bool(getattr(template, "boya_ciktisi", True)),
        "siparisCiktisi": bool(getattr(template, "siparis_ciktisi", True)),
        "optimizasyonDetayliCiktisi": bool(getattr(template, "optimizasyon_detayli_ciktisi", True)),
        "optimizasyonDetaysizCiktisi": bool(getattr(template, "optimizasyon_detaysiz_ciktisi", True)),
    }


def _build_template_formula_context(project_system: CartSystem) -> dict[str, float]:
    values = _variable_values_from_ps(project_system)
    context = {
        str(key): float(value)
        for key, value in values.items()
        if value not in (None, "")
    }
    aliases = {
        "width": context.get("sistem_genislik", float(getattr(project_system, "width_mm", 0) or 0)),
        "height": context.get("sistem_yukseklik", float(getattr(project_system, "height_mm", 0) or 0)),
        "quantity": context.get("sistem_adet", float(getattr(project_system, "quantity", 0) or 0)),
    }
    aliases["w"] = aliases["width"]
    aliases["h"] = aliases["height"]
    aliases["q"] = aliases["quantity"]
    aliases["width_mm"] = aliases["width"]
    aliases["height_mm"] = aliases["height"]
    aliases["count"] = aliases["quantity"]
    aliases["adet"] = aliases["quantity"]
    context.update(aliases)
    return context


def _evaluate_template_formula(
    formula: str | None,
    *,
    context: dict[str, float],
    field_label: str,
    allow_none: bool = False,
) -> float | None:
    if formula in (None, ""):
        if allow_none:
            return None
        raise ValueError(f"{field_label} formula is required")

    expression = str(formula).strip()
    if not expression:
        if allow_none:
            return None
        raise ValueError(f"{field_label} formula is required")

    def _eval_node(node: ast.AST) -> float:
        if isinstance(node, ast.Expression):
            return _eval_node(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)):
                return float(node.value)
            raise ValueError(f"{field_label} formula contains unsupported constant")
        if isinstance(node, ast.Name):
            if node.id in context:
                return float(context[node.id])
            raise ValueError(f"{field_label} formula references unknown variable '{node.id}'")
        if isinstance(node, ast.BinOp):
            lhs = _eval_node(node.left)
            rhs = _eval_node(node.right)
            if isinstance(node.op, ast.Add):
                return lhs + rhs
            if isinstance(node.op, ast.Sub):
                return lhs - rhs
            if isinstance(node.op, ast.Mult):
                return lhs * rhs
            if isinstance(node.op, ast.Div):
                return lhs / rhs
            if isinstance(node.op, ast.FloorDiv):
                return lhs // rhs
            if isinstance(node.op, ast.Mod):
                return lhs % rhs
            if isinstance(node.op, ast.Pow):
                return lhs**rhs
            raise ValueError(f"{field_label} formula uses unsupported operator")
        if isinstance(node, ast.UnaryOp):
            value = _eval_node(node.operand)
            if isinstance(node.op, ast.UAdd):
                return value
            if isinstance(node.op, ast.USub):
                return -value
            raise ValueError(f"{field_label} formula uses unsupported unary operator")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name):
                raise ValueError(f"{field_label} formula uses unsupported function")
            fn = _TEMPLATE_FORMULA_FUNCTIONS.get(node.func.id)
            if fn is None:
                raise ValueError(f"{field_label} formula uses unsupported function '{node.func.id}'")
            args = [_eval_node(arg) for arg in node.args]
            return float(fn(*args))
        raise ValueError(f"{field_label} formula uses unsupported syntax")

    try:
        parsed = ast.parse(expression, mode="eval")
        return float(_eval_node(parsed))
    except ZeroDivisionError as exc:
        raise ValueError(f"{field_label} formula cannot divide by zero") from exc
    except SyntaxError as exc:
        raise ValueError(f"{field_label} formula is invalid") from exc


def _coerce_template_integer(value: float | None, *, field_label: str, allow_zero: bool = True) -> int:
    if value is None:
        raise ValueError(f"{field_label} formula result is required")
    rounded = int(round(float(value)))
    if rounded < 0 or (rounded == 0 and not allow_zero):
        comparator = "non-negative" if allow_zero else "positive"
        raise ValueError(f"{field_label} formula result must be {comparator}")
    return rounded


def _coerce_template_measurement(value: float | None, *, field_label: str) -> Decimal:
    if value is None:
        raise ValueError(f"{field_label} formula result is required")
    numeric = Decimal(str(value))
    if numeric <= 0:
        raise ValueError(f"{field_label} formula result must be positive")
    return numeric


def _build_project_system_profile_from_template(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    template: SystemProfileTemplate,
    categories: dict[str, bool],
    excluded_items: set[str],
) -> CartSystemProfile:
    context = _build_template_formula_context(project_system)
    cut_length_mm = _coerce_template_measurement(
        _evaluate_template_formula(
            template.formula_cut_length,
            context=context,
            field_label="system_profile_template.formula_cut_length",
        ),
        field_label="system_profile_template.formula_cut_length",
    )
    cut_count = validate_profile_cut_count_non_negative(
        _coerce_template_integer(
            _evaluate_template_formula(
                template.formula_cut_count,
                context=context,
                field_label="system_profile_template.formula_cut_count",
            ),
            field_label="system_profile_template.formula_cut_count",
            allow_zero=True,
        ),
        "systems.profiles",
    )
    total_weight_kg = calculate_profile_total_weight_kg(
        explicit_total_weight_kg=None,
        unit_weight=getattr(getattr(template, "profile", None), "birim_agirlik", None),
        cut_length_mm=cut_length_mm,
        cut_count=cut_count,
    )
    unit_price, price_currency, fx_rate_to_try = _resolve_project_profile_price_snapshot(
        db,
        cart,
        template.profile_id,
        is_painted=bool(getattr(template, "is_painted", False)),
    )
    row = CartSystemProfile(
        id=uuid4(),
        cart_system_id=project_system.id,
        profile_id=template.profile_id,
        profile_template_id=template.id,
        cut_length_mm=cut_length_mm,
        cut_count=cut_count,
        total_weight_kg=(total_weight_kg if total_weight_kg > 0 else None),
        unit_price=unit_price,
        price_currency=price_currency,
        fx_rate_to_try=fx_rate_to_try,
        order_index=template.order_index,
        is_cart_active=_is_project_system_item_included(
            category="profiles",
            template=template,
            categories=categories,
            excluded_items=excluded_items,
        ),
        is_painted=bool(getattr(template, "is_painted", False)),
    )
    _apply_pdf(row, _template_pdf_payload(template))
    return row


def _build_project_system_glass_from_template(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    template: SystemGlassTemplate,
    categories: dict[str, bool],
    excluded_items: set[str],
) -> CartSystemGlass:
    context = _build_template_formula_context(project_system)
    width_mm = _coerce_template_measurement(
        _evaluate_template_formula(
            template.formula_width,
            context=context,
            field_label="system_glass_template.formula_width",
        ),
        field_label="system_glass_template.formula_width",
    )
    height_mm = _coerce_template_measurement(
        _evaluate_template_formula(
            template.formula_height,
            context=context,
            field_label="system_glass_template.formula_height",
        ),
        field_label="system_glass_template.formula_height",
    )
    count = _coerce_template_integer(
        _evaluate_template_formula(
            template.formula_count,
            context=context,
            field_label="system_glass_template.formula_count",
        ),
        field_label="system_glass_template.formula_count",
        allow_zero=True,
    )
    unit_price, price_currency, fx_rate_to_try = _resolve_project_glass_price_snapshot(
        db,
        cart,
        template.glass_type_id,
    )
    row = CartSystemGlass(
        id=uuid4(),
        cart_system_id=project_system.id,
        glass_type_id=template.glass_type_id,
        glass_template_id=template.id,
        width_mm=width_mm,
        height_mm=height_mm,
        count=count,
        area_m2=(width_mm / Decimal("1000")) * (height_mm / Decimal("1000")),
        order_index=template.order_index,
        unit_price=unit_price,
        price_currency=price_currency,
        fx_rate_to_try=fx_rate_to_try,
        is_cart_active=_is_project_system_item_included(
            category="glass",
            template=template,
            categories=categories,
            excluded_items=excluded_items,
        ),
    )
    _apply_pdf(row, _template_pdf_payload(template))
    return row


def _build_project_system_material_from_template(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    template: SystemMaterialTemplate,
    categories: dict[str, bool],
    excluded_items: set[str],
    material_context_path: str,
    allow_db_variant_fallback: bool,
) -> CartSystemMaterial:
    context = _build_template_formula_context(project_system)
    count = _coerce_template_integer(
        _evaluate_template_formula(
            template.formula_quantity,
            context=context,
            field_label="system_material_template.formula_quantity",
        ),
        field_label="system_material_template.formula_quantity",
        allow_zero=True,
    )
    cut_length_value = _evaluate_template_formula(
        template.formula_cut_length,
        context=context,
        field_label="system_material_template.formula_cut_length",
        allow_none=True,
    )
    cut_length_mm = (
        _coerce_template_measurement(
            cut_length_value,
            field_label="system_material_template.formula_cut_length",
        )
        if cut_length_value is not None
        else None
    )
    material = _get_other_material_or_raise(db, template.material_id)
    normalized_variant_key, _ = _validate_other_material_project_inputs(
        db,
        material=material,
        variant_key=None,
        cut_length_mm=cut_length_mm,
        context_path=material_context_path,
        allow_missing_variant_for_optimized_system=True,
        allow_db_variant_fallback=allow_db_variant_fallback,
    )
    if template.unit_price is not None:
        unit_price, price_currency, fx_rate_to_try = _manual_price_snapshot(template.unit_price)
    else:
        unit_price, price_currency, fx_rate_to_try = _resolve_project_material_price_snapshot(
            db,
            cart,
            template.material_id,
            variant_key=normalized_variant_key,
        )
    row = CartSystemMaterial(
        id=uuid4(),
        cart_system_id=project_system.id,
        material_id=template.material_id,
        material_template_id=template.id,
        cut_length_mm=cut_length_mm,
        count=count,
        type=template.type,
        piece_length_mm=template.piece_length_mm,
        variant_key=normalized_variant_key,
        optimization_result=None,
        unit_price=unit_price,
        price_currency=price_currency,
        fx_rate_to_try=fx_rate_to_try,
        order_index=template.order_index,
        is_cart_active=_is_project_system_item_included(
            category="materials",
            template=template,
            categories=categories,
            excluded_items=excluded_items,
        ),
    )
    _apply_pdf(row, _template_pdf_payload(template))
    return row


def _build_project_system_remote_from_template(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    template: SystemRemoteTemplate,
    categories: dict[str, bool],
    excluded_items: set[str],
) -> CartSystemRemote:
    unit_price, price_currency, fx_rate_to_try = _resolve_project_remote_price_snapshot(
        db,
        cart,
        template.remote_id,
    )
    row = CartSystemRemote(
        id=uuid4(),
        cart_system_id=project_system.id,
        remote_id=template.remote_id,
        remote_template_id=template.id,
        count=1,
        unit_price=unit_price,
        price_currency=price_currency,
        fx_rate_to_try=fx_rate_to_try,
        order_index=template.order_index,
        is_cart_active=_is_project_system_item_included(
            category="remotes",
            template=template,
            categories=categories,
            excluded_items=excluded_items,
        ),
    )
    _apply_pdf(row, _template_pdf_payload(template))
    return row


def _ensure_project_system_template_children(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    categories: dict[str, bool],
    excluded_items: set[str],
    material_context_path: str,
    allow_db_variant_fallback: bool,
) -> None:
    db.flush()
    tpl_profiles, tpl_glasses, tpl_materials, tpl_remotes = _load_system_variant_template_maps(
        db,
        system_variant_id=project_system.system_variant_id,
    )

    existing_profile_template_ids = {
        row.profile_template_id
        for row in db.query(CartSystemProfile)
        .filter(CartSystemProfile.cart_system_id == project_system.id)
        .all()
        if row.profile_template_id is not None
    }
    for template in tpl_profiles.by_template_id.values():
        if template.id in existing_profile_template_ids:
            continue
        db.add(
            _build_project_system_profile_from_template(
                db,
                cart=cart,
                project_system=project_system,
                template=template,
                categories=categories,
                excluded_items=excluded_items,
            )
        )

    existing_glass_template_ids = {
        row.glass_template_id
        for row in db.query(CartSystemGlass)
        .filter(CartSystemGlass.cart_system_id == project_system.id)
        .all()
        if row.glass_template_id is not None
    }
    for template in tpl_glasses.by_template_id.values():
        if template.id in existing_glass_template_ids:
            continue
        db.add(
            _build_project_system_glass_from_template(
                db,
                cart=cart,
                project_system=project_system,
                template=template,
                categories=categories,
                excluded_items=excluded_items,
            )
        )

    existing_material_template_ids = {
        row.material_template_id
        for row in db.query(CartSystemMaterial)
        .filter(CartSystemMaterial.cart_system_id == project_system.id)
        .all()
        if row.material_template_id is not None
    }
    for template in tpl_materials.by_template_id.values():
        if template.id in existing_material_template_ids:
            continue
        db.add(
            _build_project_system_material_from_template(
                db,
                cart=cart,
                project_system=project_system,
                template=template,
                categories=categories,
                excluded_items=excluded_items,
                material_context_path=material_context_path,
                allow_db_variant_fallback=allow_db_variant_fallback,
            )
        )

    existing_remote_template_ids = {
        row.remote_template_id
        for row in db.query(CartSystemRemote)
        .filter(CartSystemRemote.cart_system_id == project_system.id)
        .all()
        if row.remote_template_id is not None
    }
    for template in tpl_remotes.by_template_id.values():
        if template.id in existing_remote_template_ids:
            continue
        db.add(
            _build_project_system_remote_from_template(
                db,
                cart=cart,
                project_system=project_system,
                template=template,
                categories=categories,
                excluded_items=excluded_items,
            )
        )


def _is_template_managed_requirement_row(item_type: str, row: Any) -> bool:
    template_field_by_type = {
        "system_profile": "profile_template_id",
        "system_glass": "glass_template_id",
        "system_material": "material_template_id",
        "system_remote": "remote_template_id",
    }
    template_field = template_field_by_type.get(item_type)
    if template_field is None:
        return False
    return getattr(row, template_field, None) is not None


def _as_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if getattr(dt, "tzinfo", None) is None:
        # Legacy naive values are treated as UTC for a stable comparison baseline.
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _get_project_last_content_change_at(db: Session, *, cart: Cart) -> Optional[datetime]:
    cart_id = cart.id
    content_max_candidates = [
        db.query(func.max(CartSystem.updated_at))
        .filter(CartSystem.cart_id == cart_id)
        .scalar(),
        db.query(func.max(CartSystemProfile.updated_at))
        .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
        .filter(CartSystem.cart_id == cart_id)
        .scalar(),
        db.query(func.max(CartSystemGlass.updated_at))
        .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
        .filter(CartSystem.cart_id == cart_id)
        .scalar(),
        db.query(func.max(CartSystemMaterial.updated_at))
        .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
        .filter(CartSystem.cart_id == cart_id)
        .scalar(),
        db.query(func.max(CartSystemRemote.updated_at))
        .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
        .filter(CartSystem.cart_id == cart_id)
        .scalar(),
        db.query(func.max(CartProduct.updated_at))
        .filter(CartProduct.cart_id == cart_id)
        .scalar(),
    ]

    normalized_candidates = [
        normalized
        for normalized in (_as_utc(value) for value in content_max_candidates)
        if normalized is not None
    ]
    if normalized_candidates:
        return max(normalized_candidates)

    fallback_updated = _as_utc(getattr(cart, "updated_at", None))
    if fallback_updated is not None:
        return fallback_updated
    return _as_utc(getattr(cart, "created_at", None))


def _resolve_project_profile_price_snapshot(
    db: Session,
    cart: Cart,
    profile_id: UUID,
    is_painted: bool,
) -> tuple[float, str, float]:
    value = resolve_item_price_with_fx(
        db,
        item_type="profile",
        item_id=profile_id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        is_painted=is_painted,
        cart=cart,
        fallback_zero=True,
    )
    return float(value.unit_price_try), value.price_currency, float(value.fx_rate_to_try)


def _resolve_project_profile_unit_price(db: Session, cart: Cart, profile_id: UUID, is_painted: bool) -> float:
    unit_price, _, _ = _resolve_project_profile_price_snapshot(
        db,
        cart,
        profile_id,
        is_painted=is_painted,
    )
    return unit_price


def _resolve_project_glass_price_snapshot(
    db: Session,
    cart: Cart,
    glass_type_id: UUID,
) -> tuple[float, str, float]:
    value = resolve_item_price_with_fx(
        db,
        item_type="glass",
        item_id=glass_type_id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        cart=cart,
        fallback_zero=True,
    )
    return float(value.unit_price_try), value.price_currency, float(value.fx_rate_to_try)


def _resolve_project_glass_unit_price(db: Session, cart: Cart, glass_type_id: UUID) -> float:
    unit_price, _, _ = _resolve_project_glass_price_snapshot(
        db,
        cart,
        glass_type_id,
    )
    return unit_price


def _resolve_project_material_price_snapshot(
    db: Session,
    cart: Cart,
    material_id: UUID,
    *,
    variant_key: object = None,
) -> tuple[float, str, float]:
    material = _get_other_material_or_raise(db, material_id)
    mode = resolve_other_material_mode(material)
    normalized_variant_key = normalize_other_material_variant_key(variant_key)

    if mode.varyantli and normalized_variant_key:
        variant = get_active_other_material_variant(
            db,
            material_id=material_id,
            variant_key=normalized_variant_key,
        )
        if variant is None:
            raise ValueError("Selected material variant was not found")
        return float(resolve_variant_price(material, variant)), "TRY", 1.0

    value = resolve_item_price_with_fx(
        db,
        item_type="other_material",
        item_id=material_id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        cart=cart,
        fallback_zero=True,
    )
    return float(value.unit_price_try), value.price_currency, float(value.fx_rate_to_try)


def _resolve_project_material_unit_price(db: Session, cart: Cart, material_id: UUID) -> float:
    unit_price, _, _ = _resolve_project_material_price_snapshot(
        db,
        cart,
        material_id,
    )
    return unit_price


def _resolve_project_remote_price_snapshot(
    db: Session,
    cart: Cart,
    remote_id: UUID,
) -> tuple[float, str, float]:
    value = resolve_item_price_with_fx(
        db,
        item_type="remote",
        item_id=remote_id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        cart=cart,
        fallback_zero=True,
    )
    return float(value.unit_price_try), value.price_currency, float(value.fx_rate_to_try)


def _resolve_project_remote_unit_price(db: Session, cart: Cart, remote_id: UUID) -> float:
    unit_price, _, _ = _resolve_project_remote_price_snapshot(
        db,
        cart,
        remote_id,
    )
    return unit_price


def _manual_price_snapshot(unit_price: object) -> tuple[float, str, float]:
    return float(unit_price or 0), "TRY", 1.0


def refresh_project_price_snapshots(
    db: Session,
    *,
    cart_id: UUID,
    include_inactive: bool = False,
) -> int:
    with suspend_price_stale_tracking(db):
        cart = _get_project_or_raise(db, cart_id)
        updated = 0

        profile_query = (
            db.query(CartSystemProfile)
            .join(CartSystem, CartSystem.id == CartSystemProfile.cart_system_id)
            .filter(CartSystem.cart_id == cart_id)
        )
        if not include_inactive:
            profile_query = profile_query.filter(CartSystemProfile.is_cart_active == True)  # noqa: E712
        for row in profile_query.all():
            unit_price, price_currency, fx_rate_to_try = _resolve_project_profile_price_snapshot(
                db,
                cart,
                row.profile_id,
                is_painted=bool(getattr(row, "is_painted", False)),
            )
            row.unit_price = unit_price
            row.price_currency = price_currency
            row.fx_rate_to_try = fx_rate_to_try
            db.add(row)
            updated += 1

        glass_query = (
            db.query(CartSystemGlass)
            .join(CartSystem, CartSystem.id == CartSystemGlass.cart_system_id)
            .filter(CartSystem.cart_id == cart_id)
        )
        if not include_inactive:
            glass_query = glass_query.filter(CartSystemGlass.is_cart_active == True)  # noqa: E712
        for row in glass_query.all():
            unit_price, price_currency, fx_rate_to_try = _resolve_project_glass_price_snapshot(
                db,
                cart,
                row.glass_type_id,
            )
            row.unit_price = unit_price
            row.price_currency = price_currency
            row.fx_rate_to_try = fx_rate_to_try
            db.add(row)
            updated += 1

        material_query = (
            db.query(CartSystemMaterial)
            .join(CartSystem, CartSystem.id == CartSystemMaterial.cart_system_id)
            .filter(CartSystem.cart_id == cart_id)
        )
        if not include_inactive:
            material_query = material_query.filter(CartSystemMaterial.is_cart_active == True)  # noqa: E712
        for row in material_query.all():
            unit_price, price_currency, fx_rate_to_try = _resolve_project_material_price_snapshot(
                db,
                cart,
                row.material_id,
                variant_key=getattr(row, "variant_key", None),
            )
            row.unit_price = unit_price
            row.price_currency = price_currency
            row.fx_rate_to_try = fx_rate_to_try
            db.add(row)
            updated += 1

        remote_query = (
            db.query(CartSystemRemote)
            .join(CartSystem, CartSystem.id == CartSystemRemote.cart_system_id)
            .filter(CartSystem.cart_id == cart_id)
        )
        if not include_inactive:
            remote_query = remote_query.filter(CartSystemRemote.is_cart_active == True)  # noqa: E712
        for row in remote_query.all():
            unit_price, price_currency, fx_rate_to_try = _resolve_project_remote_price_snapshot(
                db,
                cart,
                row.remote_id,
            )
            row.unit_price = unit_price
            row.price_currency = price_currency
            row.fx_rate_to_try = fx_rate_to_try
            db.add(row)
            updated += 1

        from app.crud import cart_product as project_product_crud

        updated += project_product_crud.refresh_project_product_price_snapshots(
            db,
            cart_id=cart_id,
            include_inactive=include_inactive,
            refresh_inventory_binding=True,
        )
        db.flush()
        return updated


def _normalize_material_uom(birim: object) -> str:
    raw = str(birim or "ADET").strip().upper()
    if raw in {"ADET", "M", "KG"}:
        return raw
    return "ADET"


def _parse_known_uom(value: object) -> str:
    raw = str(value or "").strip().upper()
    if raw not in {"ADET", "M", "KG"}:
        raise ValueError("Invalid uom value")
    return raw


def _get_other_material_or_raise(db: Session, material_id: UUID) -> OtherMaterial:
    material = (
        db.query(OtherMaterial)
        .filter(
            OtherMaterial.id == material_id,
            OtherMaterial.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if material is None:
        raise ValueError("Other material not found")
    return material


def _validate_other_material_project_inputs(
    db: Session,
    *,
    material: OtherMaterial,
    variant_key: object,
    cut_length_mm: object,
    context_path: str,
    allow_missing_variant_for_optimized_system: bool = False,
    allow_db_variant_fallback: bool = False,
) -> tuple[Optional[str], Any]:
    mode = resolve_other_material_mode(material)
    normalized_variant_key: Optional[str] = None
    variant = None

    if mode.requires_variant_key:
        normalized_variant_key = normalize_other_material_variant_key(variant_key)
        if not normalized_variant_key:
            if allow_db_variant_fallback:
                variant = get_default_active_other_material_variant(
                    db,
                    material_id=material.id,
                )
                if variant is not None:
                    normalized_variant_key = normalize_other_material_variant_key(variant.length_mm)
            if allow_missing_variant_for_optimized_system and mode.uses_other_material_optimization:
                return None, None
            if normalized_variant_key:
                pass
            elif allow_missing_variant_for_optimized_system:
                raise ValueError("variant_key is required for varyantli materials")
            else:
                raise ValueError(f"{context_path}.variant_key is required for varyantli materials")

        if variant is None:
            variant = get_active_other_material_variant(
                db,
                material_id=material.id,
                variant_key=normalized_variant_key,
            )
        if variant is None:
            raise ValueError(f"{context_path}.variant_key does not match an active material variant")

        if mode.satis_turu == "olcu" and cut_length_mm is not None:
            cut_length_decimal = Decimal(str(cut_length_mm))
            if cut_length_decimal > Decimal(str(variant.length_mm)):
                raise ValueError(f"{context_path}.cut_length_mm cannot exceed selected variant length")

        return normalized_variant_key, variant

    return None, None


def _get_active_optimizable_material_specs(db: Session, cart_id: UUID) -> dict[UUID, dict[str, str]]:
    material_specs: dict[UUID, dict[str, str]] = {}

    sys_rows = (
        db.query(
            CartSystemMaterial.material_id,
            OtherMaterial.birim,
            OtherMaterial.varyantli,
            OtherMaterial.satis_turu,
            OtherMaterial.optimizasyon_turu,
        )
        .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
        .join(OtherMaterial, OtherMaterial.id == CartSystemMaterial.material_id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemMaterial.is_cart_active == True,  # noqa: E712
            OtherMaterial.is_deleted == False,  # noqa: E712
        )
        .all()
    )

    for row in sys_rows:
        mode = resolve_other_material_mode(row)
        if not mode.uses_other_material_optimization:
            continue
        material_specs[row.material_id] = {
            "uom": inventory_uom_for_other_material(mode, birim=row.birim),
            "engine_key": str(mode.optimizasyon_turu),
        }

    return material_specs


def _get_active_optimizable_material_uom_map(db: Session, cart_id: UUID) -> dict[UUID, str]:
    return {
        material_id: str(spec["uom"])
        for material_id, spec in _get_active_optimizable_material_specs(db, cart_id).items()
    }


def get_project_optimization_requirement_flags(
    db: Session,
    *,
    cart_id: UUID,
) -> dict[str, bool]:
    return {
        "has_profiles": _project_requires_profile_optimization(db, cart_id=cart_id),
        "has_other_material": bool(_get_active_optimizable_material_specs(db, cart_id)),
        "has_remote": _project_requires_remote_optimization(db, cart_id=cart_id),
    }


def _project_requires_profile_optimization(
    db: Session,
    *,
    cart_id: UUID,
) -> bool:
    if _get_active_project_profile_id_set(db, cart_id):
        return True

    systems = (
        db.query(CartSystem.id, CartSystem.inclusion_config)
        .filter(CartSystem.cart_id == cart_id)
        .all()
    )
    if not systems:
        return False

    has_any_system_children = any(
        query.first() is not None
        for query in (
            db.query(CartSystemProfile.id)
            .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
            .filter(CartSystem.cart_id == cart_id),
            db.query(CartSystemGlass.id)
            .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(CartSystem.cart_id == cart_id),
            db.query(CartSystemMaterial.id)
            .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
            .filter(CartSystem.cart_id == cart_id),
            db.query(CartSystemRemote.id)
            .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
            .filter(CartSystem.cart_id == cart_id),
        )
    )
    if has_any_system_children:
        return False

    for _, inclusion_config in systems:
        categories, _, _ = _resolve_project_system_inclusion_state(inclusion_config)
        if categories.get("profiles", True):
            return True
    return False


def _get_project_total_system_count(
    db: Session,
    *,
    cart_id: UUID,
) -> int:
    total = (
        db.query(func.coalesce(func.sum(CartSystem.quantity), 0))
        .filter(CartSystem.cart_id == cart_id)
        .scalar()
        or 0
    )
    return int(total)


def _get_project_remote_optimization_source_ids(
    db: Session,
    *,
    cart_id: UUID,
) -> set[UUID]:
    remote_ids: set[UUID] = set()

    systems = (
        db.query(CartSystem)
        .options(selectinload(CartSystem.remotes))
        .filter(CartSystem.cart_id == cart_id)
        .all()
    )
    if not systems:
        return remote_ids

    variant_ids = {row.system_variant_id for row in systems if row.system_variant_id is not None}
    template_rows = (
        db.query(SystemRemoteTemplate)
        .join(Remote, Remote.id == SystemRemoteTemplate.remote_id)
        .filter(
            SystemRemoteTemplate.system_variant_id.in_(variant_ids) if variant_ids else False,
            Remote.is_active == True,  # noqa: E712
            Remote.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    template_map: dict[UUID, list[SystemRemoteTemplate]] = defaultdict(list)
    for row in template_rows:
        template_map[row.system_variant_id].append(row)

    for system in systems:
        categories, excluded_items, _ = _resolve_project_system_inclusion_state(getattr(system, "inclusion_config", None))
        if categories.get("remotes", True):
            for template in template_map.get(system.system_variant_id, []):
                if str(template.id) in excluded_items:
                    continue
                if template.remote_id is not None:
                    remote_ids.add(template.remote_id)
        for row in getattr(system, "remotes", []) or []:
            if bool(getattr(row, "is_cart_active", True)) and row.remote_id is not None:
                remote_ids.add(row.remote_id)

    return remote_ids


def _project_requires_remote_optimization(
    db: Session,
    *,
    cart_id: UUID,
) -> bool:
    if _get_project_total_system_count(db, cart_id=cart_id) <= 0:
        return False
    return bool(_get_project_remote_optimization_source_ids(db, cart_id=cart_id))


def _validate_remote_optimization_results(
    db: Session,
    *,
    cart_id: UUID,
    remote_payload: dict[str, Any],
) -> dict[str, Any]:
    total_system_count = _get_project_total_system_count(db, cart_id=cart_id)
    if total_system_count <= 0:
        raise ValueError("Cart does not have active systems for remote optimization.")

    plan = list(remote_payload.get("plan") or [])
    if not plan:
        raise ValueError("remote.plan must contain at least one item.")

    remote_ids: list[UUID] = []
    seen_remote_ids: set[UUID] = set()
    calculated_total_remotes = 0
    calculated_total_price = Decimal("0")
    parsed_plan: list[dict[str, Any]] = []

    for row in plan:
        try:
            remote_id = UUID(str(row.get("remote_id")))
        except Exception:
            raise ValueError("Invalid remote optimization remote_id.")

        if remote_id in seen_remote_ids:
            raise ValueError("Duplicate remote_id found in remote optimization plan.")
        seen_remote_ids.add(remote_id)
        remote_ids.append(remote_id)

        count = int(row.get("count") or 0)
        if count <= 0:
            raise ValueError("remote optimization count must be positive.")

        capacity = int(row.get("capacity") or 0)
        if capacity <= 0:
            raise ValueError("remote optimization capacity must be positive.")

        unit_price = Decimal(str(row.get("unit_price") or 0))
        if unit_price < 0:
            raise ValueError("remote optimization unit_price cannot be negative.")

        calculated_total_remotes += count
        calculated_total_price += Decimal(count) * unit_price
        parsed_plan.append(
            {
                "raw": dict(row),
                "remote_id": remote_id,
                "count": count,
                "unit_price": unit_price,
            }
        )

    remote_rows = (
        db.query(Remote.id, Remote.kapasite)
        .filter(
            Remote.id.in_(remote_ids),
            Remote.is_active == True,  # noqa: E712
            Remote.is_deleted == False,  # noqa: E712
        )
        .all()
    )
    remote_capacity_map = {
        row.id: int(row.kapasite or 0)
        for row in remote_rows
    }
    missing_remote_ids = [str(remote_id) for remote_id in remote_ids if remote_id not in remote_capacity_map]
    if missing_remote_ids:
        raise ValueError(f"Remote not found: {', '.join(missing_remote_ids)}")

    allowed_remote_ids = _get_project_remote_optimization_source_ids(db, cart_id=cart_id)
    disallowed_remote_ids = [str(remote_id) for remote_id in remote_ids if remote_id not in allowed_remote_ids]
    if disallowed_remote_ids:
        raise ValueError(
            "remote optimization plan contains remotes not allowed by the active system templates: "
            + ", ".join(disallowed_remote_ids)
        )

    calculated_total_capacity = 0
    normalized_plan: list[dict[str, Any]] = []
    for row in parsed_plan:
        current_capacity = remote_capacity_map.get(row["remote_id"], 0)
        if current_capacity <= 0:
            raise ValueError("remote optimization capacity must be positive.")
        calculated_total_capacity += current_capacity * int(row["count"])
        normalized_row = dict(row["raw"])
        normalized_row["capacity"] = current_capacity
        normalized_plan.append(normalized_row)

    provided_total_system_count = int(remote_payload.get("total_system_count") or 0)
    if provided_total_system_count != total_system_count:
        raise ValueError(
            f"remote.total_system_count mismatch. Expected {total_system_count}, got {provided_total_system_count}."
        )

    if calculated_total_capacity < total_system_count:
        raise ValueError(
            f"remote.total_capacity insufficient. Expected at least {total_system_count}, got {calculated_total_capacity}."
        )

    provided_total_remotes = int(remote_payload.get("total_remotes") or 0)
    if provided_total_remotes != calculated_total_remotes:
        raise ValueError(
            f"remote.total_remotes mismatch. Expected {calculated_total_remotes}, got {provided_total_remotes}."
        )

    provided_total_price = Decimal(str(remote_payload.get("total_price") or 0))
    if provided_total_price != calculated_total_price:
        raise ValueError(
            f"remote.total_price mismatch. Expected {calculated_total_price}, got {provided_total_price}."
        )

    return {
        "plan": normalized_plan,
        "total_system_count": total_system_count,
        "total_remotes": calculated_total_remotes,
        "total_price": provided_total_price,
    }


def _validate_other_material_optimization_deductions(
    db: Session,
    *,
    cart_id: UUID,
    deductions: list[dict],
    requested_engine_key: object = None,
) -> tuple[Optional[str], dict[str, Any]]:
    material_specs = _get_active_optimizable_material_specs(db, cart_id)
    if not material_specs:
        raise ValueError("Cart does not have active optimizasyonlu materials.")

    for row in deductions:
        item_type = str(row.get("item_type") or "").strip().lower()
        if item_type != "other_material":
            raise ValueError("For other_material optimization, all deductions must have item_type='other_material'.")

        try:
            item_id = UUID(str(row.get("item_id")))
        except Exception:
            raise ValueError("Invalid deduction item_id.")

        if item_id not in material_specs:
            raise ValueError("optimization deduction item_id is not an active optimizable system material")

        variant_key = normalize_other_material_variant_key(row.get("variant_key"))
        if not variant_key:
            raise ValueError("variant_key is required for other_material optimization deduction.")

        qty = float(row.get("qty") or 0)
        if qty <= 0:
            raise ValueError("qty must be positive for other_material optimization deduction.")

        expected_uom = material_specs[item_id]["uom"]
        actual_uom = _parse_known_uom(row.get("uom"))
        if actual_uom != expected_uom:
            raise ValueError(
                f"uom mismatch for material {item_id}. Expected '{expected_uom}', got '{actual_uom}'."
            )

    return resolve_other_material_engine_metadata(
        requested_engine_key=requested_engine_key,
        material_engine_by_id={
            material_id: spec.get("engine_key")
            for material_id, spec in material_specs.items()
        },
        deductions=deductions,
    )


def _get_active_project_profile_id_set(db: Session, cart_id: UUID) -> set[UUID]:
    profile_ids: set[UUID] = set()

    sys_rows = (
        db.query(CartSystemProfile.profile_id)
        .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemProfile.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    product_rows = (
        db.query(Product.source_id)
        .join(CartProduct, CartProduct.product_id == Product.id)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.is_active == True,  # noqa: E712
            Product.source_type == "profile",
        )
        .all()
    )
    for (profile_id,) in [*sys_rows, *product_rows]:
        profile_ids.add(profile_id)
    return profile_ids


def _validate_profile_optimization_deductions(
    db: Session,
    *,
    cart_id: UUID,
    deductions: list[dict],
) -> None:
    active_project_profiles = _get_active_project_profile_id_set(db, cart_id)
    if not active_project_profiles:
        raise ValueError("Cart does not have active profiles.")

    for row in deductions:
        item_type = str(row.get("item_type") or "").strip().lower()
        if item_type != "profile":
            raise ValueError("For profile optimization, all deductions must have item_type='profile'.")

        try:
            item_id = UUID(str(row.get("item_id")))
        except Exception:
            raise ValueError("Invalid deduction item_id.")

        if item_id not in active_project_profiles:
            raise ValueError("Deduction item_id must belong to an active cart profile.")

        variant_key = str(row.get("variant_key") or "").strip()
        if not variant_key:
            raise ValueError("variant_key is required for profile optimization deduction.")

        qty = float(row.get("qty") or 0)
        if qty <= 0:
            raise ValueError("qty must be positive for profile optimization deduction.")

        uom = _parse_known_uom(row.get("uom"))
        if uom != "ADET":
            raise ValueError("uom must be 'ADET' for profile optimization deductions.")

    profile_ids = sorted({UUID(str(row["item_id"])) for row in deductions}, key=str)
    valid_ids = {
        row[0]
        for row in db.query(Profile.id)
        .filter(Profile.id.in_(profile_ids), Profile.is_deleted == False)  # noqa: E712
        .all()
    }
    missing = [str(pid) for pid in profile_ids if pid not in valid_ids]
    if missing:
        raise ValueError(f"Profile not found: {', '.join(missing)}")


def validate_project_optimization_sections(
    db: Session,
    *,
    cart_id: UUID,
    profile_deductions: Optional[list[dict]] = None,
    other_material_deductions: Optional[list[dict]] = None,
    other_material_engine_key: object = None,
    remote_results: Optional[dict[str, Any]] = None,
) -> dict[str, dict[str, Any]]:
    metadata: dict[str, dict[str, Any]] = {}

    if profile_deductions is not None:
        _validate_profile_optimization_deductions(
            db,
            cart_id=cart_id,
            deductions=profile_deductions,
        )

    if other_material_deductions is not None:
        canonical_engine_key, engine_snapshot = _validate_other_material_optimization_deductions(
            db,
            cart_id=cart_id,
            deductions=other_material_deductions,
            requested_engine_key=other_material_engine_key,
        )
        metadata["other_material"] = {
            "engine_key": canonical_engine_key,
            "engine_snapshot": engine_snapshot,
        }

    if remote_results is not None:
        metadata["remote"] = {
            "results": _validate_remote_optimization_results(
                db,
                cart_id=cart_id,
                remote_payload=remote_results,
            )
        }

    return metadata


def _upsert_project_optimization_row(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    optimization_type: str,
    deductions: Optional[list[dict]] = None,
    engine_key: object = None,
    results: Optional[dict[str, Any]] = None,
) -> CartOptimization:
    normalized_deductions = deductions or []
    metadata = validate_project_optimization_sections(
        db,
        cart_id=cart_id,
        profile_deductions=normalized_deductions if optimization_type == "profile" else None,
        other_material_deductions=normalized_deductions if optimization_type == "other_material" else None,
        other_material_engine_key=engine_key if optimization_type == "other_material" else None,
        remote_results=results if optimization_type == "remote" else None,
    )

    engine_used: Optional[str] = None
    engine_snapshot: Optional[dict[str, Any]] = None
    encoded_results = jsonable_encoder(results) if results is not None else None
    if optimization_type == "other_material":
        engine_used = metadata["other_material"].get("engine_key")
        engine_snapshot = metadata["other_material"].get("engine_snapshot")
    elif optimization_type == "profile":
        engine_snapshot = build_profile_engine_snapshot(
            source="api_payload",
            deductions=normalized_deductions,
        )
    elif optimization_type == "remote":
        encoded_results = jsonable_encoder(metadata["remote"].get("results"))

    encoded_deductions = jsonable_encoder(normalized_deductions) if deductions is not None else None
    obj = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == optimization_type,
        )
        .first()
    )
    if obj is None:
        obj = CartOptimization(
            cart_id=cart_id,
            optimization_type=optimization_type,
        )
        db.add(obj)

    obj.engine_used = engine_used
    obj.engine_snapshot = engine_snapshot
    obj.status = "current"
    obj.results = encoded_results
    obj.deductions = encoded_deductions
    obj.optimized_at = datetime.now(timezone.utc)
    obj.created_by = actor_id
    db.flush()
    return obj


def upsert_project_optimization(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    payload: OptimizationSaveIn,
) -> dict:
    _get_project_or_raise(db, cart_id)

    touched_rows: list[CartOptimization] = []
    try:
        if payload.profile is not None:
            touched_rows.append(
                _upsert_project_optimization_row(
                    db,
                    cart_id=cart_id,
                    actor_id=actor_id,
                    optimization_type="profile",
                    deductions=[row.dict() for row in (payload.profile.deductions or [])],
                )
            )
        if payload.other_material is not None:
            touched_rows.append(
                _upsert_project_optimization_row(
                    db,
                    cart_id=cart_id,
                    actor_id=actor_id,
                    optimization_type="other_material",
                    deductions=[row.dict() for row in (payload.other_material.deductions or [])],
                    engine_key=payload.other_material.engine_key,
                )
            )
        if payload.remote is not None:
            touched_rows.append(
                _upsert_project_optimization_row(
                    db,
                    cart_id=cart_id,
                    actor_id=actor_id,
                    optimization_type="remote",
                    results=payload.remote.dict(),
                )
            )

        db.commit()
    except Exception:
        db.rollback()
        raise

    for row in touched_rows:
        db.refresh(row)

    return get_project_optimization_status(db, cart_id=cart_id)


def get_project_optimization_status(
    db: Session,
    *,
    cart_id: UUID,
) -> dict:
    _get_project_or_raise(db, cart_id)
    rows = (
        db.query(CartOptimization)
        .filter(CartOptimization.cart_id == cart_id)
        .all()
    )
    out = {
        "profile": {"status": "none"},
        "other_material": {"status": "none"},
        "remote": {"status": "none"},
    }
    for row in rows:
        if row.optimization_type not in {"profile", "other_material", "remote"}:
            continue
        out[row.optimization_type] = serialize_optimization_detail(
            optimization_type=row.optimization_type,
            status=row.status,
            optimized_at=row.optimized_at,
            deductions=row.deductions,
            results=row.results,
            engine_used=row.engine_used,
            engine_snapshot=getattr(row, "engine_snapshot", None),
        )

    requirements = {
        "profile": _project_requires_profile_optimization(db, cart_id=cart_id),
        "other_material": bool(_get_active_optimizable_material_uom_map(db, cart_id)),
        "remote": _project_requires_remote_optimization(db, cart_id=cart_id),
    }
    required_types = [opt_type for opt_type, required in requirements.items() if required]
    required_statuses = [str((out.get(opt_type) or {}).get("status") or "none") for opt_type in required_types]
    if not required_statuses:
        overall_status = "current"
    elif all(status == "current" for status in required_statuses):
        overall_status = "current"
    elif any(status == "stale" for status in required_statuses):
        overall_status = "stale"
    else:
        overall_status = "none"

    readiness = get_project_pdf_readiness(db, cart_id=cart_id)
    out["overall_status"] = overall_status
    out["pdf_allowed"] = bool(readiness.get("can_generate"))
    return out


def serialize_project_optimization_row(row: CartOptimization) -> dict[str, Any]:
    return serialize_optimization_detail(
        optimization_type=str(row.optimization_type),
        status=row.status,
        optimized_at=row.optimized_at,
        deductions=row.deductions,
        results=row.results,
        engine_used=row.engine_used,
        engine_snapshot=getattr(row, "engine_snapshot", None),
    )


def set_project_optimization_status(
    db: Session,
    *,
    cart_id: UUID,
    optimization_type: str,
    status: str,
) -> CartOptimization:
    _get_project_or_raise(db, cart_id)
    if optimization_type not in {"profile", "other_material", "remote"}:
        raise ValueError("Invalid optimization_type")
    if status != "stale":
        raise ValueError("Only status='stale' is supported")

    row = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == optimization_type,
        )
        .first()
    )
    if row is None:
        raise ValueError("Optimization record not found")
    if str(row.status) != "current":
        raise ValueError("Only current optimization can be set to stale")

    row.status = "stale"
    db.commit()
    db.refresh(row)
    return row


def invalidate_project_optimizations(
    db: Session,
    *,
    cart_id: UUID,
    actor: AppUser,
    optimization_types: Optional[list[str]] = None,
    commit: bool = True,
) -> int:
    query = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.status == "current",
        )
    )
    if optimization_types:
        query = query.filter(CartOptimization.optimization_type.in_(optimization_types))

    updated = query.update({"status": "stale"}, synchronize_session=False)
    if commit:
        db.commit()
    else:
        db.flush()
    return int(updated or 0)


def invalidate_project_stock_sync_if_approved(
    db: Session,
    *,
    cart_id: UUID,
    commit: bool = True,
) -> int:
    _get_project_or_raise(db, cart_id)
    updated = (
        db.query(Cart)
        .filter(
            Cart.id == cart_id,
            Cart.is_teklif == False,  # noqa: E712
        )
        .update(
            {
                "stock_last_synced_at": None,
                "stock_last_sync_batch_id": None,
                "stock_last_sync_by": None,
            },
            synchronize_session=False,
        )
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return int(updated or 0)


def _project_content_counts(
    db: Session,
    *,
    cart_id: UUID,
) -> dict[str, int]:
    system_count = (
        db.query(func.count(CartSystem.id))
        .filter(CartSystem.cart_id == cart_id)
        .scalar()
        or 0
    )
    product_count = (
        db.query(func.count(CartProduct.id))
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.is_active == True,  # noqa: E712
        )
        .scalar()
        or 0
    )
    return {
        "system_count": int(system_count),
        "product_count": int(product_count),
        "extra_count": 0,
    }


def _pdf_readiness_reason_for_status(*, optimization_type: str, status: str) -> str:
    if optimization_type == "profile":
        if status == "stale":
            return (
                "Profil optimizasyonu guncel degil. Proje iceriginde degisiklik "
                "yapilmis, optimizasyonun yeniden calistirilmasi gerekiyor."
            )
        return (
            "Sistem iceren projede profil optimizasyonu yapilmamis. "
            "PDF ciktisi icin once optimizasyon calistirilmalidir."
        )

    if optimization_type == "remote":
        if status == "stale":
            return (
                "Kumanda optimizasyonu guncel degil. Proje iceriginde degisiklik "
                "yapilmis, optimizasyonun yeniden calistirilmasi gerekiyor."
            )
        return (
            "Kumanda secimi gereken sistemler icin guncel kumanda optimizasyonu bulunmuyor. "
            "PDF ciktisi icin once optimizasyon calistirilmalidir."
        )

    if status == "stale":
        return (
            "Malzeme optimizasyonu guncel degil. Proje iceriginde degisiklik "
            "yapilmis, optimizasyonun yeniden calistirilmasi gerekiyor."
        )
    return (
        "Optimizasyon gerektiren malzemeler icin guncel malzeme optimizasyonu bulunmuyor. "
        "PDF ciktisi icin once optimizasyon calistirilmalidir."
    )


def get_project_pdf_readiness(
    db: Session,
    *,
    cart_id: UUID,
) -> dict:
    cart = _get_project_or_raise(db, cart_id)
    reasons: list[str] = []
    warnings: list[str] = []

    counts = _project_content_counts(db, cart_id=cart_id)
    has_systems = counts["system_count"] > 0
    has_products = counts["product_count"] > 0
    has_extras = counts["extra_count"] > 0

    if not has_systems and not has_products and not has_extras:
        reasons.append("Projede hicbir kalem bulunmuyor.")

    if has_systems:
        requires_profile_optimization = _project_requires_profile_optimization(db, cart_id=cart_id)
        profile_opt = (
            db.query(CartOptimization)
            .filter(
                CartOptimization.cart_id == cart_id,
                CartOptimization.optimization_type == "profile",
            )
            .first()
        )
        profile_status = str(getattr(profile_opt, "status", "none") or "none")
        if requires_profile_optimization and profile_status != "current":
            reasons.append(
                _pdf_readiness_reason_for_status(
                    optimization_type="profile",
                    status=profile_status,
                )
            )

        has_optimizable_material = bool(_get_active_optimizable_material_uom_map(db, cart_id))
        if has_optimizable_material:
            material_opt = (
                db.query(CartOptimization)
                .filter(
                    CartOptimization.cart_id == cart_id,
                    CartOptimization.optimization_type == "other_material",
                )
                .first()
            )
            material_status = str(getattr(material_opt, "status", "none") or "none")
            if material_status != "current":
                reasons.append(
                    _pdf_readiness_reason_for_status(
                        optimization_type="other_material",
                        status=material_status,
                    )
                )

        if _project_requires_remote_optimization(db, cart_id=cart_id):
            remote_opt = (
                db.query(CartOptimization)
                .filter(
                    CartOptimization.cart_id == cart_id,
                    CartOptimization.optimization_type == "remote",
                )
                .first()
            )
            remote_status = str(getattr(remote_opt, "status", "none") or "none")
            if remote_status != "current":
                reasons.append(
                    _pdf_readiness_reason_for_status(
                        optimization_type="remote",
                        status=remote_status,
                    )
                )

    if not has_systems and has_products:
        warnings.append("Bu teklif sadece urun icerir, optimizasyon gerekli degildir.")

    if getattr(cart, "customer_id", None) is None:
        warnings.append("Musteri bilgisi eklenmemis. PDF'de musteri alani bos kalacaktir.")

    if bool(getattr(cart, "is_teklif", True)):
        warnings.append("Bu bir sepet/tekliftir. Fiyatlar taslaktir, kesin fiyat siparis onayinda olusur.")

    allowed = len(reasons) == 0
    return {
        "can_generate": allowed,
        "allowed": allowed,
        "reasons": reasons,
        "warnings": warnings,
        "content_summary": {
            "has_systems": has_systems,
            "has_products": has_products,
            "has_extras": has_extras,
        },
    }


def get_project_profile_allowed_lengths(db: Session, cart_id: UUID) -> List[dict]:
    rows = (
        db.query(
            CartVariantProfileAllowedLength.system_variant_id,
            ProfileLength.profile_id,
            ProfileLength.length_mm,
        )
        .join(ProfileLength, CartVariantProfileAllowedLength.profile_length_id == ProfileLength.id)
        .filter(
            CartVariantProfileAllowedLength.cart_id == cart_id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .all()
    )
    grouped: dict = {}
    for variant_id, profile_id, length_mm in rows:
        grouped.setdefault((variant_id, profile_id), []).append(int(length_mm))

    item_map: dict = {}
    for (variant_id, profile_id), vals in grouped.items():
        item_map[(variant_id, profile_id)] = {
            "system_variant_id": variant_id,
            "profile_id": profile_id,
            "allowed_lengths_mm": sorted(set(vals)),
            "mode": "SUBSET",
        }

    none_settings = (
        db.query(
            CartVariantProfileAllowedLengthSetting.system_variant_id,
            CartVariantProfileAllowedLengthSetting.profile_id,
        )
        .filter(
            CartVariantProfileAllowedLengthSetting.cart_id == cart_id,
            CartVariantProfileAllowedLengthSetting.mode == "NONE",
        )
        .all()
    )
    for variant_id, profile_id in none_settings:
        item_map[(variant_id, profile_id)] = {
            "system_variant_id": variant_id,
            "profile_id": profile_id,
            "allowed_lengths_mm": [],
            "mode": "NONE",
        }

    items = list(item_map.values())
    items.sort(key=lambda x: (str(x["system_variant_id"]), str(x["profile_id"])))
    return items


def replace_project_profile_allowed_lengths(db: Session, cart_id: UUID, payload: CartProfileAllowedLengthsIn) -> None:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    items = payload.items or []
    variant_ids = {it.system_variant_id for it in items}
    if variant_ids:
        existing = {
            r[0]
            for r in db.query(SystemVariant.id)
            .filter(SystemVariant.id.in_(variant_ids))
            .all()
        }
        missing = [str(v) for v in variant_ids if v not in existing]
        if missing:
            raise ValueError(f"SystemVariant not found: {', '.join(missing)}")

    db.query(CartVariantProfileAllowedLength).filter(
        CartVariantProfileAllowedLength.cart_id == cart_id
    ).delete(synchronize_session=False)
    db.query(CartVariantProfileAllowedLengthSetting).filter(
        CartVariantProfileAllowedLengthSetting.cart_id == cart_id
    ).delete(synchronize_session=False)
    db.flush()

    for it in items:
        allowed = _normalize_lengths_mm(it.allowed_lengths_mm or [])
        if not allowed:
            db.add(
                CartVariantProfileAllowedLengthSetting(
                    cart_id=cart_id,
                    system_variant_id=it.system_variant_id,
                    profile_id=it.profile_id,
                    mode="NONE",
                )
            )
            continue

        db.add(
            CartVariantProfileAllowedLengthSetting(
                cart_id=cart_id,
                system_variant_id=it.system_variant_id,
                profile_id=it.profile_id,
                mode="SUBSET",
            )
        )
        pl_rows = (
            db.query(ProfileLength.id, ProfileLength.length_mm)
            .filter(
                ProfileLength.profile_id == it.profile_id,
                ProfileLength.length_mm.in_(allowed),
                ProfileLength.is_active == True,  # noqa: E712
            )
            .all()
        )
        found = {int(mm): pid for pid, mm in pl_rows}
        missing = [mm for mm in allowed if mm not in found]
        if missing:
            raise ValueError(f"Length(s) {missing} is not available for profile {it.profile_id}")
        for mm in allowed:
            db.add(
                CartVariantProfileAllowedLength(
                    cart_id=cart_id,
                    system_variant_id=it.system_variant_id,
                    profile_length_id=found[mm],
                )
            )

    db.commit()

# ------------------------------------------------------------
# PDF yardımcıları
# ------------------------------------------------------------

PDF_MAP_IN = {
    "camCiktisi": "cam_ciktisi",
    "profilAksesuarCiktisi": "profil_aksesuar_ciktisi",
    "boyaCiktisi": "boya_ciktisi",
    "siparisCiktisi": "siparis_ciktisi",
    "optimizasyonDetayliCiktisi": "optimizasyon_detayli_ciktisi",
    "optimizasyonDetaysizCiktisi": "optimizasyon_detaysiz_ciktisi",
}

def _apply_pdf(obj: Any, pdf_model_or_dict: Any) -> None:
    """CREATE/UPDATE sırasında payload.pdf geldiyse ORM kolonlarına uygular."""
    if not pdf_model_or_dict:
        return
    if hasattr(pdf_model_or_dict, "dict"):
        data = pdf_model_or_dict.dict(exclude_unset=True)
    elif isinstance(pdf_model_or_dict, dict):
        data = pdf_model_or_dict
    else:
        return
    for k, v in data.items():
        col = PDF_MAP_IN.get(k)
        if col is not None and v is not None:
            setattr(obj, col, bool(v))

def _pdf_from_obj(obj: Any) -> dict:
    """GET tarafında ORM objesinden camelCase pdf sözlüğü üret."""
    return {
        "camCiktisi":                  bool(getattr(obj, "cam_ciktisi", True)),
        "profilAksesuarCiktisi":      bool(getattr(obj, "profil_aksesuar_ciktisi", True)),
        "boyaCiktisi":                bool(getattr(obj, "boya_ciktisi", True)),
        "siparisCiktisi":             bool(getattr(obj, "siparis_ciktisi", True)),
        "optimizasyonDetayliCiktisi": bool(getattr(obj, "optimizasyon_detayli_ciktisi", True)),
        "optimizasyonDetaysizCiktisi":bool(getattr(obj, "optimizasyon_detaysiz_ciktisi", True)),
    }

# ---- Sentinel (gönderilmedi / dokunma) ----
class _SentinelType:
    __slots__ = ()

    def __repr__(self) -> str:
        return "NOT_GIVEN"

_SENTINEL: "_SentinelType" = _SentinelType()
# ------------------------------------------------------------
# Yardımcılar
# ------------------------------------------------------------

# def _generate_project_code(db: Session, owner_id: UUID) -> str:
#     """
#     Kullanıcıya özel artan proje kodu üretir.
#     Son projeyi created_by=owner_id filtresiyle bulur; TALU-xxxxx formatındaki numarayı arttırır.
#     Bulunamazsa 10000'dan başlar.
#     """
#     last = (
#         db.query(Cart)
#           .filter(Cart.created_by == owner_id)
#           .order_by(Cart.created_at.desc())
#           .first()
#     )
#     if last and isinstance(last.cart_code, str) and last.cart_code.startswith("TALU-"):
#         try:
#             n = int(last.cart_code.split("-", 1)[1]) + 1
#         except (ValueError, IndexError):
#             n = 10000
#     else:
#         n = 10000
#     return f"TALU-{n}"
def _format_code_from_rule(rule: CartCodeRule, number: int) -> str:
    pad = getattr(rule, "padding", 0)
    sep = getattr(rule, "separator", "-")
    if pad and pad > 0:
        return f"{rule.prefix}{sep}{number:0{pad}d}"
    return f"{rule.prefix}{sep}{number}"


def _get_owner_rule(db: Session, owner_id: UUID) -> CartCodeRule | None:
    return db.query(CartCodeRule).filter(
        CartCodeRule.owner_id == owner_id,
        CartCodeRule.is_active == True
    ).first()


def _normalize_vars_and_dimensions(
    variable_values: Optional[dict],
    width_mm: Optional[float],
    height_mm: Optional[float],
    quantity: Optional[int],
) -> tuple[dict, float, float, int]:
    """
    Precedence: variable_values -> w/h/q. Ensures base keys exist and numbers are rounded.
    """
    var_map = dict(variable_values or {})

    def _num(val):
        try:
            return float(val)
        except (TypeError, ValueError):
            return None

    w = _num(var_map.get("sistem_genislik"))
    h = _num(var_map.get("sistem_yukseklik"))
    q = _num(var_map.get("sistem_adet"))

    if w is None:
        w = _num(width_mm)
    if h is None:
        h = _num(height_mm)
    if q is None:
        q = _num(quantity)

    w_val = round(w) if w is not None else 0
    h_val = round(h) if h is not None else 0
    q_val = int(round(q)) if q is not None else 0

    var_map["sistem_genislik"] = w_val
    var_map["sistem_yukseklik"] = h_val
    var_map["sistem_adet"] = q_val

    return var_map, w_val, h_val, q_val


def _variable_values_from_ps(ps: CartSystem) -> dict:
    """
    Returns variable_values with base keys ensured from stored columns.
    """
    base_map = dict(getattr(ps, "variable_values", {}) or {})
    w = float(ps.width_mm) if ps.width_mm is not None else 0
    h = float(ps.height_mm) if ps.height_mm is not None else 0
    q = int(ps.quantity) if ps.quantity is not None else 0
    base_map.setdefault("sistem_genislik", w)
    base_map.setdefault("sistem_yukseklik", h)
    base_map.setdefault("sistem_adet", q)
    return base_map

# ------------------------------------------------------------
# Proje CRUD
# ------------------------------------------------------------

def create_project(db: Session, payload: CartCreate, created_by: UUID) -> Cart:
    if payload.folder_id is not None:
        folder = (
            db.query(CartFolder.id)
            .filter(
                CartFolder.id == payload.folder_id,
                CartFolder.created_by == created_by,
                CartFolder.is_active == True,  # noqa: E712
            )
            .first()
        )
        if not folder:
            raise ValueError("Folder not found")

    # 0) İlgili kullanıcı için kural yoksa varsayılan PROFORMA-1 kuralını oluştur
    get_or_create_default_rule(db, created_by)
    # 1) Sıradaki kodu üret (kilitli)
    next_n, code = issue_next_code_in_tx(db, created_by)

    # 2) Proje objesini oluştur
    today = datetime.now(timezone.utc)
    is_teklif_val = True if payload.is_teklif is None else bool(payload.is_teklif)

    cart = Cart(
        id=uuid4(),
        customer_id=None,
        folder_id=payload.folder_id,
        cart_name=payload.cart_name,
        created_by=created_by,
        cart_code=code,
        created_at=today,
        press_price=payload.press_price,
        painted_price=payload.painted_price,
        use_cart_override=False,
        is_teklif=is_teklif_val,
        paint_status="durum belirtilmedi",
        glass_status="durum belirtilmedi",
        production_status="durum belirtilmedi",
        # teklif değilse onay tarihi şimdi, teklifse None
        approval_date=(today if is_teklif_val is False else None),
    )

    db.add(cart)
    db.flush()  # cart.id hazır

    # 3) Ledger’a UPSERT (tek yerden)
    upsert = pg_insert(CartCodeLedger).values(
        owner_id=created_by,
        number=next_n,
        cart_id=cart.id,
        cart_code=code,
    ).on_conflict_do_update(
        index_elements=[CartCodeLedger.owner_id, CartCodeLedger.number],
        set_={
            "cart_id": cart.id,
            "cart_code": code,
        },
    )
    db.execute(upsert)

    # 4) Tek commit (unique çakışmasına karşı retry)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()

        # — Yeni code/number çek
        next_n, code = issue_next_code_in_tx(db, created_by)

        # — Proje kodunu güncelle
        cart.cart_code = code
        db.add(cart)
        db.flush()

        # — Ledger UPSERT tekrar
        upsert2 = pg_insert(CartCodeLedger).values(
            owner_id=created_by,
            number=next_n,
            cart_id=cart.id,
            cart_code=code,
        ).on_conflict_do_update(
            index_elements=[CartCodeLedger.owner_id, CartCodeLedger.number],
            set_={
                "cart_id": cart.id,
                "cart_code": code,
            },
        )
        db.execute(upsert2)
        db.commit()

    db.refresh(cart)
    return cart





def get_projects(
    db: Session,
    owner_id: UUID,
    name: Optional[str] = None,
    limit: Optional[int] = None,
    offset: int = 0,
    is_teklif: Optional[bool] = None,
    paint_status: Optional[str] = None,
    glass_status: Optional[str] = None,
    production_status: Optional[str] = None,
    customer_id: Optional[UUID] = None,
    # ✅ YENİ
    proje_sorted: Optional[bool] = None,
    teklifler_sorted: Optional[bool] = None,
) -> list[Cart]:
    """
    Kendi projelerini döndürür (+ customer_name).
    """
    # 🔹 Cart + Customer.name (LEFT JOIN)
    query = (
        db.query(
            Cart,
            Customer.name.label("customer_name"),
            Customer.company_name.label("company_name"),
        )
        .join(Customer, Customer.id == Cart.customer_id, isouter=True)
        .filter(Cart.created_by == owner_id)
    )

    # Arama
    if name:
        like_val = f"%{name.lower()}%"
        query = query.filter(func.lower(Cart.cart_name).like(like_val))

    # Filtreler
    if is_teklif is not None:
        query = query.filter(Cart.is_teklif == bool(is_teklif))
    if paint_status:
        query = query.filter(Cart.paint_status == paint_status.strip())
    if glass_status:
        query = query.filter(Cart.glass_status == glass_status.strip())
    if production_status:
        query = query.filter(Cart.production_status == production_status.strip())
    if customer_id:
        query = query.filter(Cart.customer_id == customer_id)

    # Sıralama
    if is_teklif is False:
        # Projeler (onaylılar) → approval_date + created_at
        if proje_sorted is True:
            query = query.order_by(Cart.approval_date.asc(), Cart.created_at.asc())
        else:
            # False veya None: mevcut mantık (ters = desc)
            query = query.order_by(Cart.approval_date.desc(), Cart.created_at.desc())
    elif is_teklif is True:
        # Teklifler → created_at
        if teklifler_sorted is True:
            query = query.order_by(Cart.created_at.asc())
        else:
            # False veya None: mevcut mantık (ters = desc)
            query = query.order_by(Cart.created_at.desc())
    else:
        # is_teklif filtresi yoksa genel davranış: mevcut default’u koru (desc)
        # (İleri geliştirme: karışık listede tür-bazlı yön ayrımı istenirse CASE ile yapılabilir.)
        query = query.order_by(Cart.created_at.desc())


    rows = query.all()

    # 🔹 Pydantic'in görmesi için attribute enjekte et
    projects: list[Cart] = []
    for proj, cust_name, company_name in rows:
        setattr(proj, "customer_name", cust_name or "")
        setattr(proj, "company_name", company_name or "")
        projects.append(proj)

    return projects




def get_projects_page(
    db: Session,
    owner_id: UUID,
    name: Optional[str],
    code: Optional[str],
    limit: int,
    offset: int,
    is_teklif: Optional[bool] = None,
    paint_status: Optional[str] = None,
    glass_status: Optional[str] = None,
    production_status: Optional[str] = None,
    customer_id: Optional[UUID] = None,
    folder_id: Optional[UUID] = None,
    no_folder: Optional[bool] = None,
    # ✅ YENİ
    proje_sorted: Optional[bool] = None,
    teklifler_sorted: Optional[bool] = None,
) -> Tuple[List[Cart], int]:
    """
    Sayfalı liste (+ customer_name).
    """
    # 🔹 Items için JOIN'lı sorgu
    items_q = (
        db.query(
            Cart,
            Customer.name.label("customer_name"),
            Customer.company_name.label("company_name"),
            CartFolder.name.label("folder_name"),
        )
        .join(Customer, Customer.id == Cart.customer_id, isouter=True)
        .join(
            CartFolder,
            and_(
                CartFolder.id == Cart.folder_id,
                CartFolder.created_by == owner_id,
                CartFolder.is_active == True,  # noqa: E712
            ),
            isouter=True,
        )
        .filter(Cart.created_by == owner_id)
    )

    # 🔹 Count için JOIN'siz, sade Cart sorgusu (çoğalmayı önlemek için)
    count_q = db.query(func.count(Cart.id)).filter(Cart.created_by == owner_id)

    # Metin aramaları
    if name:
        like_val = f"%{name.lower()}%"
        items_q = items_q.filter(func.lower(Cart.cart_name).like(like_val))
        count_q = count_q.filter(func.lower(Cart.cart_name).like(like_val))
    if code:
        code_like = f"%{code.lower()}%"
        items_q = items_q.filter(func.lower(Cart.cart_code).like(code_like))
        count_q = count_q.filter(func.lower(Cart.cart_code).like(code_like))

    # Durum + müşteri filtreleri
    if is_teklif is not None:
        items_q = items_q.filter(Cart.is_teklif == bool(is_teklif))
        count_q = count_q.filter(Cart.is_teklif == bool(is_teklif))
    if paint_status:
        items_q = items_q.filter(Cart.paint_status == paint_status.strip())
        count_q = count_q.filter(Cart.paint_status == paint_status.strip())
    if glass_status:
        items_q = items_q.filter(Cart.glass_status == glass_status.strip())
        count_q = count_q.filter(Cart.glass_status == glass_status.strip())
    if production_status:
        items_q = items_q.filter(Cart.production_status == production_status.strip())
        count_q = count_q.filter(Cart.production_status == production_status.strip())
    if customer_id:
        items_q = items_q.filter(Cart.customer_id == customer_id)
        count_q = count_q.filter(Cart.customer_id == customer_id)
    if folder_id is not None and bool(no_folder):
        raise ValueError("folder_id and no_folder cannot be used together")
    if folder_id is not None:
        items_q = items_q.filter(Cart.folder_id == folder_id)
        count_q = count_q.filter(Cart.folder_id == folder_id)
    elif bool(no_folder):
        items_q = items_q.filter(Cart.folder_id.is_(None))
        count_q = count_q.filter(Cart.folder_id.is_(None))

    # Toplam
    total = count_q.scalar() or 0

    # Sıralama
    if is_teklif is False:
        order_clause = (
            [Cart.approval_date.asc(), Cart.created_at.asc()]
            if proje_sorted is True
            else [Cart.approval_date.desc(), Cart.created_at.desc()]
        )
    elif is_teklif is True:
        order_clause = (
            [Cart.created_at.asc()]
            if teklifler_sorted is True
            else [Cart.created_at.desc()]
        )
    else:
        # Karışık listede varsayılanı koruyoruz (mevcut davranış)
        order_clause = [Cart.created_at.desc()]


    rows = (
        items_q.order_by(*order_clause)
               .offset(offset)
               .limit(limit)
               .all()
    )

    # 🔹 customer_name'i attribute olarak enjekte et
    projects: List[Cart] = []
    for proj, cust_name, company_name, folder_name in rows:
        setattr(proj, "customer_name", cust_name or "")
        setattr(proj, "company_name", company_name or "")
        setattr(proj, "folder_name", folder_name or None)
        projects.append(proj)

    return projects, total




def get_project(db: Session, cart_id: UUID) -> Optional[Cart]:
    """
    Tekil proje (sahiplik kontrolü route katmanında yapılır).
    """
    return db.query(Cart).filter(Cart.id == cart_id).first()


def _get_project_or_raise(db: Session, cart_id: UUID) -> Cart:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    return cart


def assert_project_editable(cart: Cart) -> None:
    # Requirements are editable for both draft and approved projects.
    return


def _normalize_project_profile_deductions(
    profile_deductions: List[ProfileDeductionIn],
) -> List[tuple[UUID, str, int]]:
    if not profile_deductions:
        return []

    dedupe: dict[tuple[UUID, str], int] = defaultdict(int)
    for row in profile_deductions:
        qty = int(row.qty)
        if qty <= 0:
            raise ValueError("profile_deductions.qty must be positive")
        variant_key = _normalize_profile_variant_key(row.variant_key)
        if not variant_key:
            raise ValueError("profile_deductions.variant_key cannot be empty")
        dedupe[(row.profile_id, variant_key)] += qty

    normalized: List[tuple[UUID, str, int]] = []
    for (profile_id, variant_key), qty in sorted(dedupe.items(), key=lambda x: (str(x[0][0]), x[0][1])):
        normalized.append((profile_id, variant_key, qty))
    return normalized


def replace_project_profile_deductions_snapshot(
    db: Session,
    cart_id: UUID,
    profile_deductions: List[ProfileDeductionIn],
    *,
    commit: bool = False,
) -> int:
    _get_project_or_raise(db, cart_id)
    normalized = _normalize_project_profile_deductions(profile_deductions)

    profile_ids = sorted({profile_id for profile_id, _, _ in normalized}, key=str)
    valid_ids = {
        row[0]
        for row in db.query(Profile.id)
        .filter(Profile.id.in_(profile_ids), Profile.is_deleted == False)  # noqa: E712
        .all()
    }
    missing = [str(pid) for pid in profile_ids if pid not in valid_ids]
    if missing:
        raise ValueError(f"Profile not found: {', '.join(missing)}")

    db.query(CartProfileDeduction).filter(CartProfileDeduction.cart_id == cart_id).delete(
        synchronize_session=False
    )
    for profile_id, variant_key, qty in normalized:
        db.add(
            CartProfileDeduction(
                cart_id=cart_id,
                profile_id=profile_id,
                variant_key=variant_key,
                qty=qty,
            )
        )

    if commit:
        db.commit()
    else:
        db.flush()
    return len(normalized)


def update_project(db: Session, cart_id: UUID, payload: CartUpdate) -> Optional[Cart]:
    proj = get_project(db, cart_id)
    if not proj:
        return None

    data = payload.dict(exclude_unset=True)

    if "is_teklif" in data:
        raise ValueError("is_teklif can only be changed via inventory approval service")
    data.pop("profile_deductions", None)

    # created_at açıkça gönderildiyse güncelle
    if "created_at" in data:
        proj.created_at = data["created_at"]

    # Basit alanlar
    if "customer_id" in data:
        proj.customer_id = data["customer_id"]
    if "folder_id" in data:
        if data["folder_id"] is not None:
            folder = (
                db.query(CartFolder.id)
                .filter(
                    CartFolder.id == data["folder_id"],
                    CartFolder.created_by == proj.created_by,
                    CartFolder.is_active == True,  # noqa: E712
                )
                .first()
            )
            if not folder:
                raise ValueError("Folder not found")
        proj.folder_id = data["folder_id"]
    if "cart_name" in data:
        proj.cart_name = data["cart_name"]
    if "press_price" in data:
        proj.press_price = data["press_price"]
    if "painted_price" in data:
        proj.painted_price = data["painted_price"]
    if "profile_color_id" in data:
        proj.profile_color_id = data["profile_color_id"]
    if "glass_color_id" in data:
        proj.glass_color_id = data["glass_color_id"]

    # 🆕 Status alanları
    if "paint_status" in data and data["paint_status"] is not None:
        proj.paint_status = data["paint_status"]
    if "glass_status" in data and data["glass_status"] is not None:
        proj.glass_status = data["glass_status"]
    if "production_status" in data and data["production_status"] is not None:
        proj.production_status = data["production_status"]

    db.commit()
    db.refresh(proj)
    return proj


def update_project_code_by_number(
    db: Session,
    cart_id: UUID,
    owner_id: UUID,
    new_number: int
) -> Optional[Cart]:
    proj = get_project(db, cart_id)
    if not proj:
        return None

    rule = _get_owner_rule(db, owner_id)
    if not rule:
        raise ValueError("Önce proje kodu kuralınızı oluşturun.")

    # Alt sınır kuralı
    if new_number < rule.start_number:
        raise ValueError(f"Bu kural için izin verilen en küçük sayı: {rule.start_number}")

    # Ledger: bu sayı zaten kullanılmış mı?
    used = (
        db.query(CartCodeLedger)
          .filter(CartCodeLedger.owner_id == owner_id,
                  CartCodeLedger.number == new_number)
          .first()
    )
    if used and used.cart_id is not None and used.cart_id != cart_id:
        # Başka projeye ait -> yasak
        raise ValueError("Bu numara daha önce kullanılmış.")

    # Yeni kodu üret
    new_code = f"{rule.prefix}{rule.separator}{new_number}"

    # Global benzersizlik (cart.cart_code UNIQUE)
    exists = (
        db.query(Cart)
        .filter(Cart.cart_code == new_code, Cart.id != cart_id)
        .first()
    )
    if exists:
        raise ValueError("Bu proje kodu (prefix+numara) zaten kullanılıyor.")

    # Kodu uygula
    proj.cart_code = new_code

    # Ledger'ı bağla (INSERT veya UPDATE)
    # (Kendi projemizse, reserved satır olabilir; yoksa oluştururuz.)
    if used is None:
        db.add(CartCodeLedger(
            owner_id=owner_id,
            number=new_number,
            cart_id=cart_id,
            cart_code=new_code,
        ))
    else:
        used.cart_id = cart_id
        used.cart_code = new_code
        db.add(used)

    # Bilgi amaçlı current_number'ı ileri al
    if new_number > rule.current_number:
        rule.current_number = new_number
        db.add(rule)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ValueError("Bu proje kodu (prefix+numara) zaten kullanılıyor.")

    db.refresh(proj)
    return proj


def update_project_all(
    db: Session,
    cart_id: UUID,
    payload: CartUpdate,
    owner_id: UUID,
) -> Optional[Cart]:
    # Proje sahibine ait mi?
    proj = (
        db.query(Cart)
          .filter(Cart.id == cart_id, Cart.created_by == owner_id)
          .first()
    )
    if not proj:
        return None

    # Müşteri sahiplik kontrolü (varsa)
    if payload.customer_id is not None and payload.customer_id != proj.customer_id:
        cust = (
            db.query(Customer)
              .filter(
                  Customer.id == payload.customer_id,
                  Customer.dealer_id == owner_id,
                  Customer.is_deleted == False,
              )
              .first()
        )
        if not cust:
            raise ValueError("Customer not found or not owned by you.")

    # ✅ Serbest proje kodu güncellemesi (prefix dahil, ledger'a dokunmuyoruz)
    if payload.cart_code is not None:
        new_code = payload.cart_code.strip()
        if not new_code:
            raise ValueError("Geçerli bir cart_code girin.")

        # Global benzersizlik (Cart.cart_code UNIQUE)
        exists = (
            db.query(Cart)
              .filter(Cart.cart_code == new_code, Cart.id != cart_id)
              .first()
        )
        if exists:
            raise ValueError("Bu proje kodu başka bir projede zaten kullanılıyor.")

        # Projeye uygula
        proj.cart_code = new_code
        # Not: Ledger/Rule güncellenmez; serbest metin kodudur.

    # Alanları uygula
    data = payload.dict(exclude_unset=True)
    if "is_teklif" in data:
        raise ValueError("is_teklif can only be changed via inventory approval service")
    # Serbest proje kodunu yukarıda işledik; aşağıdaki genel alandan uzak tut
    data.pop("cart_code", None)
    data.pop("profile_deductions", None)

    if "created_at" in data:
        proj.created_at = data["created_at"]
    if "cart_name" in data:
        proj.cart_name = data["cart_name"]
    if "customer_id" in data:
        proj.customer_id = data["customer_id"]
    if "folder_id" in data:
        if data["folder_id"] is not None:
            folder = (
                db.query(CartFolder.id)
                .filter(
                    CartFolder.id == data["folder_id"],
                    CartFolder.created_by == owner_id,
                    CartFolder.is_active == True,  # noqa: E712
                )
                .first()
            )
            if not folder:
                raise ValueError("Folder not found")
        proj.folder_id = data["folder_id"]
    if "press_price" in data:
        proj.press_price = data["press_price"]
    if "painted_price" in data:
        proj.painted_price = data["painted_price"]
    if "profile_color_id" in data:
        proj.profile_color_id = data["profile_color_id"]
    if "glass_color_id" in data:
        proj.glass_color_id = data["glass_color_id"]

    # 🆕 Status alanları
    if "paint_status" in data and data["paint_status"] is not None:
        proj.paint_status = data["paint_status"]
    if "glass_status" in data and data["glass_status"] is not None:
        proj.glass_status = data["glass_status"]
    if "production_status" in data and data["production_status"] is not None:
        proj.production_status = data["production_status"]

    db.commit()
    db.refresh(proj)
    return proj




def delete_project(db: Session, cart_id: UUID, owner_id: Optional[UUID] = None) -> bool:
    """
    Hard delete. owner_id verilirse sahiplik filtresi de uygulanır.
    """
    q = db.query(Cart).filter(Cart.id == cart_id)
    if owner_id is not None:
        q = q.filter(Cart.created_by == owner_id)
    deleted = q.delete()
    db.commit()
    return bool(deleted)


def update_project_code(db: Session, cart_id: UUID, new_code: str) -> Optional[Cart]:
    # Benzersizlik kontrolü (global)
    exists = (
        db.query(Cart)
        .filter(Cart.cart_code == new_code, Cart.id != cart_id)
        .first()
    )
    if exists:
        raise ValueError("Bu proje kodu başka bir projede zaten kullanılıyor.")

    cart = get_project(db, cart_id)
    if not cart:
        return None

    cart.cart_code = new_code
    db.commit()
    db.refresh(cart)
    return cart


def _populate_project_system_children(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    system_requirement: SystemRequirement,
    material_context_path: str,
    allow_db_variant_fallback: bool,
) -> None:
    normalized_inclusion_config = normalize_project_system_inclusion_config(
        getattr(system_requirement, "inclusion_config", None)
    )
    categories, excluded_items, _ = _resolve_project_system_inclusion_state(normalized_inclusion_config)
    project_system.inclusion_config = normalized_inclusion_config

    tpl_profiles, tpl_glasses, tpl_materials, tpl_remotes = _load_system_variant_template_maps(
        db,
        system_variant_id=system_requirement.system_variant_id,
    )
    _validate_project_system_excluded_items(
        excluded_items=excluded_items,
        template_lookups=(tpl_profiles, tpl_glasses, tpl_materials, tpl_remotes),
    )

    for p in system_requirement.profiles:
        tpl = _resolve_template_from_lookup(
            lookup=tpl_profiles,
            source_id=p.profile_id,
            source_attr="profile_id",
            template_id=getattr(p, "template_id", None),
            order_index=getattr(p, "order_index", None),
            category_label="systems.profiles",
        )
        p_active = getattr(p, "is_cart_active", None)
        if p_active is None:
            p_active = True
        normalized_cut_count = validate_profile_cut_count_non_negative(
            p.cut_count,
            "systems.profiles",
        )
        profile_unit_weight = getattr(getattr(tpl, "profile", None), "birim_agirlik", None)
        if profile_unit_weight is None:
            profile_obj = db.query(Profile).filter(Profile.id == p.profile_id).first()
            profile_unit_weight = getattr(profile_obj, "birim_agirlik", None)
        derived_total_weight_kg = calculate_profile_total_weight_kg(
            explicit_total_weight_kg=getattr(p, "total_weight_kg", None),
            unit_weight=profile_unit_weight,
            cut_length_mm=p.cut_length_mm,
            cut_count=normalized_cut_count,
        )
        p_color_id = getattr(p, "profile_color_id", None)
        p_color_text = getattr(p, "profile_color_text", None)
        is_painted_val = bool(getattr(tpl, "is_painted", False)) if tpl is not None else False
        profile_unit_price, profile_currency, profile_fx_rate = _resolve_project_profile_price_snapshot(
            db,
            cart,
            p.profile_id,
            is_painted=is_painted_val,
        )
        obj = CartSystemProfile(
            id=uuid4(),
            cart_system_id=project_system.id,
            profile_id=p.profile_id,
            profile_template_id=(getattr(tpl, "id", None) if tpl is not None else None),
            cut_length_mm=p.cut_length_mm,
            cut_count=normalized_cut_count,
            total_weight_kg=(derived_total_weight_kg if derived_total_weight_kg > 0 else None),
            order_index=(tpl.order_index if tpl is not None else None),
            is_painted=is_painted_val,
            unit_price=profile_unit_price,
            price_currency=profile_currency,
            fx_rate_to_try=profile_fx_rate,
            is_cart_active=bool(p_active)
            and _is_project_system_item_included(
                category="profiles",
                template=tpl,
                categories=categories,
                excluded_items=excluded_items,
            ),
            profile_color_id=p_color_id,
            profile_color_text=p_color_text,
        )
        _apply_pdf(obj, getattr(p, "pdf", None))
        db.add(obj)

    for g in system_requirement.glasses:
        tpl = _resolve_template_from_lookup(
            lookup=tpl_glasses,
            source_id=g.glass_type_id,
            source_attr="glass_type_id",
            template_id=getattr(g, "template_id", None),
            order_index=getattr(g, "order_index", None),
            category_label="systems.glasses",
        )
        g_active = getattr(g, "is_cart_active", None)
        if g_active is None:
            g_active = True
        glass_unit_price = getattr(g, "unit_price", None)
        glass_currency = "TRY"
        glass_fx_rate = 1.0
        if glass_unit_price is None:
            glass_unit_price, glass_currency, glass_fx_rate = _resolve_project_glass_price_snapshot(
                db,
                cart,
                g.glass_type_id,
            )
        else:
            glass_unit_price, glass_currency, glass_fx_rate = _manual_price_snapshot(glass_unit_price)
        obj = CartSystemGlass(
            id=uuid4(),
            cart_system_id=project_system.id,
            glass_type_id=g.glass_type_id,
            glass_template_id=(getattr(tpl, "id", None) if tpl is not None else None),
            width_mm=g.width_mm,
            height_mm=g.height_mm,
            count=g.count,
            area_m2=g.area_m2,
            order_index=(tpl.order_index if tpl is not None else None),
            unit_price=glass_unit_price,
            price_currency=glass_currency,
            fx_rate_to_try=glass_fx_rate,
            is_cart_active=bool(g_active)
            and _is_project_system_item_included(
                category="glass",
                template=tpl,
                categories=categories,
                excluded_items=excluded_items,
            ),
            glass_color_id_1=getattr(g, "glass_color_id_1", None),
            glass_color_text_1=getattr(g, "glass_color_1", None),
            glass_color_id_2=getattr(g, "glass_color_id_2", None),
            glass_color_text_2=getattr(g, "glass_color_2", None),
        )
        _apply_pdf(obj, getattr(g, "pdf", None))
        db.add(obj)

    for m in system_requirement.materials:
        tpl = _resolve_template_from_lookup(
            lookup=tpl_materials,
            source_id=m.material_id,
            source_attr="material_id",
            template_id=getattr(m, "template_id", None),
            order_index=getattr(m, "order_index", None),
            category_label="systems.materials",
        )
        m_active = getattr(m, "is_cart_active", None)
        if m_active is None:
            m_active = True
        material = _get_other_material_or_raise(db, m.material_id)
        normalized_variant_key, _ = _validate_other_material_project_inputs(
            db,
            material=material,
            variant_key=getattr(m, "variant_key", None),
            cut_length_mm=m.cut_length_mm,
            context_path=material_context_path,
            allow_missing_variant_for_optimized_system=True,
            allow_db_variant_fallback=allow_db_variant_fallback,
        )

        typ = m.type if m.type is not None else (tpl.type if tpl else None)
        piece_len = m.piece_length_mm if m.piece_length_mm is not None else (tpl.piece_length_mm if tpl else None)
        unit_price = getattr(m, "unit_price", None)
        material_currency = "TRY"
        material_fx_rate = 1.0
        if unit_price is None:
            if tpl is not None and tpl.unit_price is not None:
                unit_price = float(tpl.unit_price)
            else:
                unit_price, material_currency, material_fx_rate = _resolve_project_material_price_snapshot(
                    db,
                    cart,
                    m.material_id,
                    variant_key=normalized_variant_key,
                )
            if material_currency == "TRY" and material_fx_rate == 1.0:
                unit_price, material_currency, material_fx_rate = _manual_price_snapshot(unit_price)
        else:
            unit_price, material_currency, material_fx_rate = _manual_price_snapshot(unit_price)

        obj = CartSystemMaterial(
            id=uuid4(),
            cart_system_id=project_system.id,
            material_id=m.material_id,
            material_template_id=(getattr(tpl, "id", None) if tpl is not None else None),
            cut_length_mm=m.cut_length_mm,
            count=m.count,
            type=typ,
            piece_length_mm=piece_len,
            variant_key=normalized_variant_key,
            optimization_result=getattr(m, "optimization_result", None),
            unit_price=unit_price,
            price_currency=material_currency,
            fx_rate_to_try=material_fx_rate,
            order_index=(tpl.order_index if tpl is not None else None),
            is_cart_active=bool(m_active)
            and _is_project_system_item_included(
                category="materials",
                template=tpl,
                categories=categories,
                excluded_items=excluded_items,
            ),
        )
        _apply_pdf(obj, getattr(m, "pdf", None))
        db.add(obj)

    for r in getattr(system_requirement, "remotes", []) or []:
        tpl = _resolve_template_from_lookup(
            lookup=tpl_remotes,
            source_id=r.remote_id,
            source_attr="remote_id",
            template_id=getattr(r, "template_id", None),
            order_index=getattr(r, "order_index", None),
            category_label="systems.remotes",
        )
        unit_price = r.unit_price
        remote_currency = "TRY"
        remote_fx_rate = 1.0
        if unit_price is None:
            unit_price, remote_currency, remote_fx_rate = _resolve_project_remote_price_snapshot(
                db,
                cart,
                r.remote_id,
            )
        else:
            unit_price, remote_currency, remote_fx_rate = _manual_price_snapshot(unit_price)
        r_active = getattr(r, "is_cart_active", None)
        if r_active is None:
            r_active = True

        obj = CartSystemRemote(
            id=uuid4(),
            cart_system_id=project_system.id,
            remote_id=r.remote_id,
            remote_template_id=(getattr(tpl, "id", None) if tpl is not None else None),
            count=r.count,
            unit_price=unit_price,
            price_currency=remote_currency,
            fx_rate_to_try=remote_fx_rate,
            order_index=(tpl.order_index if tpl is not None else None),
            is_cart_active=bool(r_active)
            and _is_project_system_item_included(
                category="remotes",
                template=tpl,
                categories=categories,
                excluded_items=excluded_items,
            ),
        )
        _apply_pdf(obj, getattr(r, "pdf", None))
        db.add(obj)

    _ensure_project_system_template_children(
        db,
        cart=cart,
        project_system=project_system,
        categories=categories,
        excluded_items=excluded_items,
        material_context_path=material_context_path,
        allow_db_variant_fallback=allow_db_variant_fallback,
    )


def _sync_project_system_children_inclusion_flags(
    db: Session,
    *,
    cart: Cart,
    project_system: CartSystem,
    inclusion_config: Any,
) -> None:
    categories, excluded_items, normalized_inclusion_config = _resolve_project_system_inclusion_state(inclusion_config)
    project_system.inclusion_config = normalized_inclusion_config
    tpl_profiles, tpl_glasses, tpl_materials, tpl_remotes = _load_system_variant_template_maps(
        db,
        system_variant_id=project_system.system_variant_id,
    )
    _validate_project_system_excluded_items(
        excluded_items=excluded_items,
        template_lookups=(tpl_profiles, tpl_glasses, tpl_materials, tpl_remotes),
    )
    _ensure_project_system_template_children(
        db,
        cart=cart,
        project_system=project_system,
        categories=categories,
        excluded_items=excluded_items,
        material_context_path="systems.materials",
        allow_db_variant_fallback=True,
    )
    db.flush()

    for row in (
        db.query(CartSystemProfile)
        .filter(CartSystemProfile.cart_system_id == project_system.id)
        .all()
    ):
        tpl = _resolve_existing_template_from_lookup(
            lookup=tpl_profiles,
            source_id=row.profile_id,
            source_attr="profile_id",
            template_id=getattr(row, "profile_template_id", None),
            order_index=getattr(row, "order_index", None),
        )
        if tpl is not None and getattr(row, "profile_template_id", None) is None:
            row.profile_template_id = tpl.id
        row.is_cart_active = _is_project_system_item_included(
            category="profiles",
            template=tpl,
            categories=categories,
            excluded_items=excluded_items,
        )
        db.add(row)
    for row in (
        db.query(CartSystemGlass)
        .filter(CartSystemGlass.cart_system_id == project_system.id)
        .all()
    ):
        tpl = _resolve_existing_template_from_lookup(
            lookup=tpl_glasses,
            source_id=row.glass_type_id,
            source_attr="glass_type_id",
            template_id=getattr(row, "glass_template_id", None),
            order_index=getattr(row, "order_index", None),
        )
        if tpl is not None and getattr(row, "glass_template_id", None) is None:
            row.glass_template_id = tpl.id
        row.is_cart_active = _is_project_system_item_included(
            category="glass",
            template=tpl,
            categories=categories,
            excluded_items=excluded_items,
        )
        db.add(row)
    for row in (
        db.query(CartSystemMaterial)
        .filter(CartSystemMaterial.cart_system_id == project_system.id)
        .all()
    ):
        tpl = _resolve_existing_template_from_lookup(
            lookup=tpl_materials,
            source_id=row.material_id,
            source_attr="material_id",
            template_id=getattr(row, "material_template_id", None),
            order_index=getattr(row, "order_index", None),
        )
        if tpl is not None and getattr(row, "material_template_id", None) is None:
            row.material_template_id = tpl.id
        row.is_cart_active = _is_project_system_item_included(
            category="materials",
            template=tpl,
            categories=categories,
            excluded_items=excluded_items,
        )
        db.add(row)
    for row in (
        db.query(CartSystemRemote)
        .filter(CartSystemRemote.cart_system_id == project_system.id)
        .all()
    ):
        tpl = _resolve_existing_template_from_lookup(
            lookup=tpl_remotes,
            source_id=row.remote_id,
            source_attr="remote_id",
            template_id=getattr(row, "remote_template_id", None),
            order_index=getattr(row, "order_index", None),
        )
        if tpl is not None and getattr(row, "remote_template_id", None) is None:
            row.remote_template_id = tpl.id
        row.is_cart_active = _is_project_system_item_included(
            category="remotes",
            template=tpl,
            categories=categories,
            excluded_items=excluded_items,
        )
        db.add(row)

# ------------------------------------------------------------
# Gereksinimler (sistem + ekstra)
# ------------------------------------------------------------

def add_systems_to_project(
    db: Session,
    cart_id: UUID,
    payload: CartSystemsUpdate
) -> Cart:
    """
    Projeye sistemleri ve ekstra malzemeleri ekler.
    NOT: Extra requirements artık sistem döngüsünün DIŞINDA ekleniyor (bug fix).
    """
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    # --- Sistemler
    for sys_req in payload.systems:
        var_map, w_val, h_val, q_val = _normalize_vars_and_dimensions(
            getattr(sys_req, "variable_values", None),
            getattr(sys_req, "width_mm", None),
            getattr(sys_req, "height_mm", None),
            getattr(sys_req, "quantity", None),
        )
        ps = CartSystem(
            id=uuid4(),
            cart_id=cart.id,
            system_variant_id=sys_req.system_variant_id,
            width_mm=w_val,
            height_mm=h_val,
            quantity=q_val,
            variable_values=var_map,
        )
        bind_project_system_lineage(
            db,
            project_system=ps,
            source_kind="local",
        )
        db.add(ps)
        db.flush()
        _populate_project_system_children(
            db,
            cart=cart,
            project_system=ps,
            system_requirement=sys_req,
            material_context_path="systems.materials",
            allow_db_variant_fallback=True,
        )

    # Proje seviyesi ekstra malzemeler artik migrated CartProduct olarak tutuluyor.
    for extra in payload.extra_requirements:
        create_project_extra_material(
            db,
            cart_id=cart.id,
            material_id=extra.material_id,
            count=extra.count,
            variant_key=getattr(extra, "variant_key", None),
            cut_length_mm=extra.cut_length_mm,
            unit_price=getattr(extra, "unit_price", None),
            commit=False,
        )

    db.commit()
    db.refresh(cart)
    return cart



def update_systems_for_project(
    db: Session,
    cart_id: UUID,
    payload: CartSystemsUpdate
) -> Optional[Cart]:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    # mevcut tüm içerikleri sil
    _delete_project_system_rows(db, cart_id)
    (
        db.query(CartProduct)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.migrated_from_type == "extra_material",
        )
        .delete(synchronize_session=False)
    )
    db.commit()

    return add_systems_to_project(db, cart_id, payload)


def _delete_project_system_rows(db: Session, cart_id: UUID) -> None:
    system_ids_sq = (
        db.query(CartSystem.id)
        .filter(CartSystem.cart_id == cart_id)
        .subquery()
    )
    system_ids_select = select(system_ids_sq.c.id)

    db.query(CartSystemProfile).filter(
        CartSystemProfile.cart_system_id.in_(system_ids_select)
    ).delete(synchronize_session=False)
    db.query(CartSystemGlass).filter(
        CartSystemGlass.cart_system_id.in_(system_ids_select)
    ).delete(synchronize_session=False)
    db.query(CartSystemMaterial).filter(
        CartSystemMaterial.cart_system_id.in_(system_ids_select)
    ).delete(synchronize_session=False)
    db.query(CartSystemRemote).filter(
        CartSystemRemote.cart_system_id.in_(system_ids_select)
    ).delete(synchronize_session=False)  # 🆕
    db.query(CartSystem).filter(CartSystem.cart_id == cart_id).delete(synchronize_session=False)


def get_project_requirements(
    db: Session,
    cart_id: UUID
) -> Tuple[List[CartSystem], List[_ExtraMaterialRequirementRow]]:
    systems = (
        db.query(CartSystem)
          .filter(CartSystem.cart_id == cart_id)
          .all()
    )
    extras = _list_project_extra_material_rows(db, cart_id=cart_id)
    return systems, extras


def set_project_requirement_active(
    db: Session,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    active: bool,
    *,
    commit: bool = True,
) -> bool:
    cart = _get_project_or_raise(db, cart_id)

    if item_type == "system_profile":
        obj = (
            db.query(CartSystemProfile)
            .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemProfile.id == item_id,
            )
            .first()
        )
    elif item_type == "system_glass":
        obj = (
            db.query(CartSystemGlass)
            .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemGlass.id == item_id,
            )
            .first()
        )
    elif item_type == "system_material":
        obj = (
            db.query(CartSystemMaterial)
            .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemMaterial.id == item_id,
            )
            .first()
        )
    elif item_type == "system_remote":
        obj = (
            db.query(CartSystemRemote)
            .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemRemote.id == item_id,
            )
            .first()
        )
    else:
        return False

    if not obj:
        return False

    if _is_template_managed_requirement_row(item_type, obj):
        raise ValueError(
            "Template-derived requirement active state is controlled by system inclusion. "
            "Use the inclusion endpoint instead."
        )

    if item_type == "system_profile":
        validate_profile_cut_count_non_negative(
            getattr(obj, "cut_count", 0),
            "system_profile",
        )

    obj.is_cart_active = bool(active)
    if commit:
        db.commit()
    else:
        db.flush()
    return True


def bulk_update_project_requirement_items(
    db: Session,
    cart_id: UUID,
    items: List[dict],
    *,
    commit: bool = True,
) -> Tuple[int, List[dict]]:
    cart = _get_project_or_raise(db, cart_id)

    allowed_fields = {
        "system_profile": {
            "cut_length_mm",
            "cut_count",
            "total_weight_kg",
            "is_painted",
            "profile_color_id",
            "profile_color_text",
            "unit_price",
            "order_index",
            "is_cart_active",
        },
        "system_glass": {
            "width_mm",
            "height_mm",
            "count",
            "glass_color_id_1",
            "glass_color_1",
            "glass_color_id_2",
            "glass_color_2",
            "unit_price",
            "order_index",
            "is_cart_active",
        },
        "system_material": {
            "cut_length_mm",
            "count",
            "type",
            "piece_length_mm",
            "variant_key",
            "optimization_result",
            "unit_price",
            "order_index",
            "is_cart_active",
        },
        "system_remote": {
            "count",
            "unit_price",
            "order_index",
            "is_cart_active",
        },
    }

    errors: List[dict] = []
    updated = 0

    for item in items:
        item_type = item.get("item_type")
        item_id = item.get("id")
        if item_type not in allowed_fields or not item_id:
            errors.append(
                {
                    "item_type": item_type,
                    "id": str(item_id) if item_id else None,
                    "message": "Invalid item_type or id",
                }
            )
            continue

        update_fields = {k: v for k, v in item.items() if k not in {"item_type", "id"}}
        invalid_fields = [k for k in update_fields.keys() if k not in allowed_fields[item_type]]
        if invalid_fields:
            errors.append(
                {
                    "item_type": item_type,
                    "id": str(item_id),
                    "message": f"Invalid fields: {', '.join(invalid_fields)}",
                }
            )
            continue
        if not update_fields:
            errors.append(
                {
                    "item_type": item_type,
                    "id": str(item_id),
                    "message": "No fields to update",
                }
            )
            continue

        if item_type == "system_profile":
            obj = (
                db.query(CartSystemProfile)
                .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
                .filter(
                    CartSystem.cart_id == cart_id,
                    CartSystemProfile.id == item_id,
                )
                .first()
            )
            if not obj:
                errors.append({"item_type": item_type, "id": str(item_id), "message": "Not found"})
                continue
            if "is_cart_active" in update_fields and _is_template_managed_requirement_row(item_type, obj):
                errors.append(
                    {
                        "item_type": item_type,
                        "id": str(item_id),
                        "message": "Template-derived requirement active state is controlled by system inclusion.",
                    }
                )
                continue
            recompute_profile_price = ("is_painted" in update_fields)
            update_fields.pop("unit_price", None)
            if not update_fields and not recompute_profile_price:
                continue
            try:
                final_cut_count = validate_profile_cut_count_non_negative(
                    update_fields.get("cut_count", obj.cut_count),
                    f"system_profile:{item_id}",
                )
            except ValueError as e:
                errors.append({"item_type": item_type, "id": str(item_id), "message": str(e)})
                continue
            if "cut_count" in update_fields:
                update_fields["cut_count"] = final_cut_count
            for key, val in update_fields.items():
                setattr(obj, key, val)
            if (
                ("total_weight_kg" not in update_fields)
                and ("cut_length_mm" in update_fields or "cut_count" in update_fields)
            ):
                profile_obj = db.query(Profile).filter(Profile.id == obj.profile_id).first()
                derived_total_weight_kg = calculate_profile_total_weight_kg(
                    explicit_total_weight_kg=None,
                    unit_weight=getattr(profile_obj, "birim_agirlik", None),
                    cut_length_mm=obj.cut_length_mm,
                    cut_count=obj.cut_count,
                )
                obj.total_weight_kg = derived_total_weight_kg if derived_total_weight_kg > 0 else None
            if recompute_profile_price:
                unit_price, price_currency, fx_rate_to_try = _resolve_project_profile_price_snapshot(
                    db,
                    cart,
                    obj.profile_id,
                    is_painted=bool(getattr(obj, "is_painted", False)),
                )
                obj.unit_price = unit_price
                obj.price_currency = price_currency
                obj.fx_rate_to_try = fx_rate_to_try

        elif item_type == "system_glass":
            obj = (
                db.query(CartSystemGlass)
                .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
                .filter(
                    CartSystem.cart_id == cart_id,
                    CartSystemGlass.id == item_id,
                )
                .first()
            )
            if not obj:
                errors.append({"item_type": item_type, "id": str(item_id), "message": "Not found"})
                continue
            if "is_cart_active" in update_fields and _is_template_managed_requirement_row(item_type, obj):
                errors.append(
                    {
                        "item_type": item_type,
                        "id": str(item_id),
                        "message": "Template-derived requirement active state is controlled by system inclusion.",
                    }
                )
                continue

            width_in = "width_mm" in update_fields
            height_in = "height_mm" in update_fields
            if "glass_color_1" in update_fields:
                obj.glass_color_text_1 = update_fields.pop("glass_color_1")
            if "glass_color_2" in update_fields:
                obj.glass_color_text_2 = update_fields.pop("glass_color_2")
            for key, val in update_fields.items():
                setattr(obj, key, val)

            if width_in or height_in:
                width_val = float(obj.width_mm) if obj.width_mm is not None else None
                height_val = float(obj.height_mm) if obj.height_mm is not None else None
                if width_val is not None and height_val is not None:
                    obj.area_m2 = (width_val / 1000.0) * (height_val / 1000.0)

        elif item_type == "system_material":
            obj = (
                db.query(CartSystemMaterial)
                .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
                .filter(
                    CartSystem.cart_id == cart_id,
                    CartSystemMaterial.id == item_id,
                )
                .first()
            )
            if not obj:
                errors.append({"item_type": item_type, "id": str(item_id), "message": "Not found"})
                continue
            if "is_cart_active" in update_fields and _is_template_managed_requirement_row(item_type, obj):
                errors.append(
                    {
                        "item_type": item_type,
                        "id": str(item_id),
                        "message": "Template-derived requirement active state is controlled by system inclusion.",
                    }
                )
                continue

            material = _get_other_material_or_raise(db, obj.material_id)
            next_cut_length_mm = update_fields.get("cut_length_mm", obj.cut_length_mm)
            next_variant_key_raw = update_fields.get("variant_key", obj.variant_key)
            try:
                normalized_variant_key, _ = _validate_other_material_project_inputs(
                    db,
                    material=material,
                    variant_key=next_variant_key_raw,
                    cut_length_mm=next_cut_length_mm,
                    context_path=f"system_material:{item_id}",
                    allow_missing_variant_for_optimized_system=True,
                )
            except ValueError as e:
                errors.append({"item_type": item_type, "id": str(item_id), "message": str(e)})
                continue

            recompute_unit_price = False
            if "variant_key" in update_fields:
                update_fields["variant_key"] = normalized_variant_key
                recompute_unit_price = True
            if "cut_length_mm" in update_fields:
                recompute_unit_price = recompute_unit_price or bool(resolve_other_material_mode(material).uses_other_material_optimization)
            if "unit_price" in update_fields and update_fields.get("unit_price") is not None:
                manual_unit_price, manual_currency, manual_fx_rate = _manual_price_snapshot(update_fields["unit_price"])
                update_fields["unit_price"] = manual_unit_price

            for key, val in update_fields.items():
                setattr(obj, key, val)

            if "unit_price" in update_fields:
                if update_fields.get("unit_price") is None:
                    unit_price, price_currency, fx_rate_to_try = _resolve_project_material_price_snapshot(
                        db,
                        cart,
                        obj.material_id,
                        variant_key=normalized_variant_key,
                    )
                    obj.unit_price = unit_price
                    obj.price_currency = price_currency
                    obj.fx_rate_to_try = fx_rate_to_try
                else:
                    obj.price_currency = manual_currency
                    obj.fx_rate_to_try = manual_fx_rate
            elif recompute_unit_price:
                unit_price, price_currency, fx_rate_to_try = _resolve_project_material_price_snapshot(
                    db,
                    cart,
                    obj.material_id,
                    variant_key=normalized_variant_key,
                )
                obj.unit_price = unit_price
                obj.price_currency = price_currency
                obj.fx_rate_to_try = fx_rate_to_try

        elif item_type == "system_remote":
            obj = (
                db.query(CartSystemRemote)
                .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
                .filter(
                    CartSystem.cart_id == cart_id,
                    CartSystemRemote.id == item_id,
                )
                .first()
            )
            if not obj:
                errors.append({"item_type": item_type, "id": str(item_id), "message": "Not found"})
                continue
            if "is_cart_active" in update_fields and _is_template_managed_requirement_row(item_type, obj):
                errors.append(
                    {
                        "item_type": item_type,
                        "id": str(item_id),
                        "message": "Template-derived requirement active state is controlled by system inclusion.",
                    }
                )
                continue

            for key, val in update_fields.items():
                setattr(obj, key, val)

        updated += 1

    if errors:
        db.rollback()
        return 0, errors

    if commit:
        db.commit()
    else:
        db.flush()
    return updated, []


def update_project_system_profile_colors(
    db: Session,
    project_system_profile_id: UUID,
    profile_color_id: "UUID | None | _SentinelType" = _SENTINEL,
    profile_color_text: "str | None | _SentinelType" = _SENTINEL,
    *,
    commit: bool = True,
):
    obj = db.query(CartSystemProfile).filter(CartSystemProfile.id == project_system_profile_id).first()
    if not obj:
        return None
    cart = (
        db.query(Cart)
        .join(CartSystem, CartSystem.cart_id == Cart.id)
        .filter(CartSystem.id == obj.cart_system_id)
        .first()
    )
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    if profile_color_id is not _SENTINEL:
        obj.profile_color_id = profile_color_id
    if profile_color_text is not _SENTINEL:
        obj.profile_color_text = profile_color_text

    if commit:
        db.commit()
        db.refresh(obj)
    else:
        db.flush()
    obj.pdf = _pdf_from_obj(obj)
    return obj


def update_project_extra_profile_colors(
    db: Session,
    extra_profile_id: UUID,
    profile_color_id: "UUID | None | _SentinelType" = _SENTINEL,
    profile_color_text: "str | None | _SentinelType" = _SENTINEL,
):
    raise ValueError("Legacy extra profile rows were removed")


def bulk_update_system_profile_color_by_profile_id(
    db: Session,
    cart_id: UUID,
    profile_id: UUID,
    update_color_id: bool,
    profile_color_id: Optional[UUID],
    update_color_text: bool,
    profile_color_text: Optional[str],
    *,
    commit: bool = True,
) -> int:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    update_cols = {}
    if update_color_id:
        update_cols[CartSystemProfile.profile_color_id] = profile_color_id
    if update_color_text:
        update_cols[CartSystemProfile.profile_color_text] = profile_color_text
    if not update_cols:
        return 0

    updated = (
        db.query(CartSystemProfile)
          .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
          .filter(
              CartSystem.cart_id == cart_id,
              CartSystemProfile.profile_id == profile_id,
          )
          .update(update_cols, synchronize_session=False)
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return int(updated or 0)


def bulk_update_project_extra_profile_colors(
    db: Session,
    items: List[dict],
) -> int:
    if items:
        raise ValueError("Legacy extra profile rows were removed")
    return 0


def add_only_systems_to_project(
    db: Session,
    cart_id: UUID,
    systems: List[SystemRequirement],
    *,
    commit: bool = True,
    enforce_editable: bool = True,
) -> Cart:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    if enforce_editable:
        assert_project_editable(cart)
    for sys_req in systems:
        var_map, w_val, h_val, q_val = _normalize_vars_and_dimensions(
            getattr(sys_req, "variable_values", None),
            getattr(sys_req, "width_mm", None),
            getattr(sys_req, "height_mm", None),
            getattr(sys_req, "quantity", None),
        )
        ps = CartSystem(
            id=uuid4(),
            cart_id=cart.id,
            system_variant_id=sys_req.system_variant_id,
            width_mm=w_val,
            height_mm=h_val,
            quantity=q_val,
            variable_values=var_map,
        )
        bind_project_system_lineage(
            db,
            project_system=ps,
            source_kind="local",
        )
        db.add(ps)
        db.flush()
        _populate_project_system_children(
            db,
            cart=cart,
            project_system=ps,
            system_requirement=sys_req,
            material_context_path="systems.materials",
            allow_db_variant_fallback=True,
        )

    if commit:
        db.commit()
        db.refresh(cart)
    return cart


def _normalize_and_validate_profile_deductions_for_snapshot(
    systems: List[SystemRequirement],
    profile_deductions: List[ProfileDeductionIn],
) -> List[tuple[UUID, str, int]]:
    expected_by_profile: dict[UUID, int] = defaultdict(int)
    for sys_req in systems:
        for profile in getattr(sys_req, "profiles", []) or []:
            cut_count = validate_profile_cut_count_non_negative(
                getattr(profile, "cut_count", 0),
                "systems.profiles",
            )
            if cut_count > 0:
                expected_by_profile[profile.profile_id] += cut_count

    incoming_rows = profile_deductions or []
    if expected_by_profile and not incoming_rows:
        raise ValueError("profile_deductions is required")
    if not expected_by_profile and not incoming_rows:
        return []

    dedupe_by_profile_variant: dict[tuple[UUID, str], int] = defaultdict(int)
    deducted_by_profile: dict[UUID, int] = defaultdict(int)

    for row in incoming_rows:
        qty = int(row.qty)
        if qty <= 0:
            raise ValueError("profile_deductions.qty must be positive")

        variant_key = _normalize_profile_variant_key(row.variant_key)
        if not variant_key:
            raise ValueError("profile_deductions.variant_key cannot be empty")

        dedupe_by_profile_variant[(row.profile_id, variant_key)] += qty
        deducted_by_profile[row.profile_id] += qty

    expected_profile_ids = set(expected_by_profile.keys())
    deducted_profile_ids = set(deducted_by_profile.keys())
    if expected_profile_ids != deducted_profile_ids:
        raise ValueError("profile_deductions profile set must exactly match systems.profiles profile set")

    for profile_id, expected_qty in expected_by_profile.items():
        deducted_qty = deducted_by_profile.get(profile_id, 0)
        if deducted_qty != expected_qty:
            raise ValueError("profile_deductions qty totals must match systems.profiles cut_count totals")

    normalized: List[tuple[UUID, str, int]] = []
    for (profile_id, variant_key), qty in sorted(
        dedupe_by_profile_variant.items(), key=lambda x: (str(x[0][0]), x[0][1])
    ):
        normalized.append((profile_id, variant_key, qty))
    return normalized


def replace_only_systems_and_profile_deductions_for_project(
    db: Session,
    cart_id: UUID,
    systems: List[SystemRequirement],
    profile_deductions: List[ProfileDeductionIn],
) -> Cart:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    normalized_deductions = _normalize_and_validate_profile_deductions_for_snapshot(
        systems=systems,
        profile_deductions=profile_deductions,
    )

    _delete_project_system_rows(db, cart_id)
    db.query(CartProfileDeduction).filter(CartProfileDeduction.cart_id == cart_id).delete(
        synchronize_session=False
    )

    cart = add_only_systems_to_project(db, cart_id, systems, commit=False)
    for profile_id, variant_key, qty in normalized_deductions:
        db.add(
            CartProfileDeduction(
                cart_id=cart_id,
                profile_id=profile_id,
                variant_key=variant_key,
                qty=qty,
            )
        )

    db.commit()
    db.refresh(cart)
    return cart


def replace_only_systems_for_project(
    db: Session,
    cart_id: UUID,
    systems: List[SystemRequirement],
    *,
    enforce_editable: bool = True,
) -> Cart:
    cart = _get_project_or_raise(db, cart_id)
    if enforce_editable:
        assert_project_editable(cart)

    _delete_project_system_rows(db, cart_id)
    # Deductions yeni endpointten yazılacak; sistem snapshot değişince eski kayıtları temizle.
    db.query(CartProfileDeduction).filter(CartProfileDeduction.cart_id == cart_id).delete(
        synchronize_session=False
    )

    cart = add_only_systems_to_project(
        db,
        cart_id,
        systems,
        commit=False,
        enforce_editable=False,
    )
    db.commit()
    db.refresh(cart)
    return cart


def add_only_extras_to_project(
    db: Session,
    cart_id: UUID,
    extras: List[ExtraRequirement],
    extra_profiles: List[ExtraProfileIn],
    extra_glasses: List[ExtraGlassIn],
    extra_remotes: Optional[List[ExtraRemoteIn]] = None,
) -> Cart:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    for extra in extras:
        create_project_extra_material(
            db,
            cart_id=cart_id,
            material_id=extra.material_id,
            count=extra.count,
            variant_key=getattr(extra, "variant_key", None),
            cut_length_mm=extra.cut_length_mm,
            unit_price=getattr(extra, "unit_price", None),
            commit=False,
        )

    if extra_profiles or extra_glasses or extra_remotes:
        raise ValueError("Legacy extra profile/glass/remote rows were removed. Use CartProduct flows.")

    db.commit()
    db.refresh(cart)
    return cart





def get_project_requirements_detailed(
    db: Session,
    cart_id: UUID,
    include_inactive: bool = False,
) -> CartRequirementsDetailedOut:
    from app.services.cart_detail import build_project_requirements_detailed

    return build_project_requirements_detailed(
        db,
        cart_id=cart_id,
        include_inactive=include_inactive,
    )


def get_project_system_material_variants(
    db: Session,
    cart_id: UUID,
) -> list[CartSystemMaterialVariantRowOut]:
    cart = get_project(db, cart_id)
    if cart is None:
        raise ValueError("Cart not found")

    rows = (
        db.query(CartSystemMaterial, CartSystem.system_variant_id, OtherMaterial)
        .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
        .join(OtherMaterial, OtherMaterial.id == CartSystemMaterial.material_id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemMaterial.is_cart_active == True,  # noqa: E712
            OtherMaterial.is_deleted == False,  # noqa: E712
        )
        .order_by(
            CartSystem.created_at.desc(),
            CartSystem.id.desc(),
            CartSystemMaterial.order_index.asc(),
            CartSystemMaterial.id.asc(),
        )
        .all()
    )

    variant_material_rows: list[tuple[CartSystemMaterial, UUID, OtherMaterial, Any]] = []
    material_by_id: dict[UUID, OtherMaterial] = {}
    material_ids: set[UUID] = set()
    for item, system_variant_id, material in rows:
        hydrated_material = hydrate_other_material_mode(material)
        mode = resolve_other_material_mode(hydrated_material)
        if not mode.uses_variant_stock:
            continue
        variant_material_rows.append((item, system_variant_id, hydrated_material, mode))
        material_by_id[hydrated_material.id] = hydrated_material
        material_ids.add(hydrated_material.id)

    variants_by_material: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    if material_ids:
        active_variants = (
            db.query(OtherMaterialVariant)
            .filter(
                OtherMaterialVariant.material_id.in_(material_ids),
                OtherMaterialVariant.is_active == True,  # noqa: E712
            )
            .order_by(
                OtherMaterialVariant.material_id.asc(),
                OtherMaterialVariant.length_mm.asc(),
                OtherMaterialVariant.id.asc(),
            )
            .all()
        )
        for variant in active_variants:
            material = material_by_id.get(variant.material_id)
            if material is None:
                continue
            variants_by_material[variant.material_id].append(
                {
                    "variant_key": normalize_other_material_variant_key(variant.length_mm),
                    "length_mm": int(variant.length_mm),
                    "label": variant.label,
                    "computed_price": float(resolve_variant_price(material, variant)),
                }
            )

    items: list[CartSystemMaterialVariantRowOut] = []
    for item, system_variant_id, material, mode in variant_material_rows:
        items.append(
            CartSystemMaterialVariantRowOut(
                cart_system_id=item.cart_system_id,
                system_variant_id=system_variant_id,
                project_system_material_id=item.id,
                material_id=item.material_id,
                count=int(item.count or 0),
                cut_length_mm=float(item.cut_length_mm) if item.cut_length_mm is not None else None,
                piece_length_mm=int(item.piece_length_mm) if item.piece_length_mm is not None else None,
                variant_key=normalize_other_material_variant_key(item.variant_key) or None,
                varyantli=mode.varyantli,
                satis_turu=mode.satis_turu,
                optimizasyon_turu=mode.optimizasyon_turu,
                variants=variants_by_material.get(item.material_id, []),
            )
        )

    return items



# ------------------------------------------------------------
# Renk güncelleme
# ------------------------------------------------------------

def update_project_colors(
    db: Session,
    cart_id: UUID,
    profile_color_id: Optional[UUID],
    glass_color_id: Optional[UUID]
) -> Optional[Cart]:
    cart = get_project(db, cart_id)
    if not cart:
        return None
    cart.profile_color_id = profile_color_id
    cart.glass_color_id = glass_color_id
    db.commit()
    db.refresh(cart)
    return cart

# ------------------------------------------------------------
# Glass color updates (system & extra)
# ------------------------------------------------------------

def update_project_system_glass_colors(
    db: Session,
    project_system_glass_id: UUID,
    glass_color_id_1: "UUID | None | _SentinelType" = _SENTINEL,
    glass_color_1: "str | None | _SentinelType" = _SENTINEL,
    glass_color_id_2: "UUID | None | _SentinelType" = _SENTINEL,
    glass_color_2: "str | None | _SentinelType" = _SENTINEL,
    *,
    commit: bool = True,
):
    obj = db.query(CartSystemGlass).filter(CartSystemGlass.id == project_system_glass_id).first()
    if not obj:
        return None
    cart = (
        db.query(Cart)
        .join(CartSystem, CartSystem.cart_id == Cart.id)
        .filter(CartSystem.id == obj.cart_system_id)
        .first()
    )
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    if glass_color_id_1 is not _SENTINEL:
        obj.glass_color_id_1 = glass_color_id_1  # None gelirse temizler
    if glass_color_1 is not _SENTINEL:
        obj.glass_color_text_1 = glass_color_1
    if glass_color_id_2 is not _SENTINEL:
        obj.glass_color_id_2 = glass_color_id_2
    if glass_color_2 is not _SENTINEL:
        obj.glass_color_text_2 = glass_color_2

    if commit:
        db.commit()
        db.refresh(obj)
    else:
        db.flush()
    obj.pdf = _pdf_from_obj(obj)
    return obj


def bulk_update_project_system_glass_colors_dual(
    db: Session,
    items: list[dict],
) -> int:
    """
    items: SystemGlassColorItem listesi
    """
    if not items:
        return 0

    ids = [it.get("project_system_glass_id") for it in items if it.get("project_system_glass_id")]
    if ids:
        projects = (
            db.query(Cart)
            .join(CartSystem, CartSystem.cart_id == Cart.id)
            .join(CartSystemGlass, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(CartSystemGlass.id.in_(ids))
            .all()
        )
        for cart in projects:
            assert_project_editable(cart)

    updated = 0
    for it in items:
        obj = db.query(CartSystemGlass).filter(CartSystemGlass.id == it["project_system_glass_id"]).first()
        if not obj:
            continue

        if "glass_color_id_1" in it:
            obj.glass_color_id_1 = it["glass_color_id_1"]
        if "glass_color_1" in it:
            obj.glass_color_text_1 = it["glass_color_1"]
        if "glass_color_id_2" in it:
            obj.glass_color_id_2 = it["glass_color_id_2"]
        if "glass_color_2" in it:
            obj.glass_color_text_2 = it["glass_color_2"]
        updated += 1
    db.commit()
    return updated


def update_project_extra_glass_colors(
    db: Session,
    extra_glass_id: UUID,
    glass_color_id_1: "UUID | None | _SentinelType" = _SENTINEL,
    glass_color_1: "str | None | _SentinelType" = _SENTINEL,
    glass_color_id_2: "UUID | None | _SentinelType" = _SENTINEL,
    glass_color_2: "str | None | _SentinelType" = _SENTINEL,
):
    raise ValueError("Legacy extra glass rows were removed")


def bulk_update_project_extra_glass_colors_dual(
    db: Session,
    items: list[dict],
) -> int:
    if items:
        raise ValueError("Legacy extra glass rows were removed")
    return 0

def bulk_update_system_glass_color_by_type(
    db: Session,
    cart_id: UUID,
    system_variant_id: UUID,
    glass_type_id: UUID,
    update_1: bool,
    glass_color_id_1: Optional[UUID],
    update_2: bool,
    glass_color_id_2: Optional[UUID],
    *,
    commit: bool = True,
) -> int:
    """
    Verilen cart_id içinde, system_variant_id + glass_type_id eşleşen TÜM CartSystemGlass
    kayıtlarının glass_color_id_1 / glass_color_id_2 değerlerini günceller.

    Yalnızca update_1 / update_2 True olan kolonlara dokunur.
    - glass_color_id_X None ise: ilgili renk TEMİZLENİR.
    - glass_color_id_X UUID ise: ilgili renge AYARLANIR.
    """
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    # 1) Etkilenecek satırların ID'lerini alt-sorgu ile çek
    id_subq = (
        db.query(CartSystemGlass.id)
          .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
          .filter(
              CartSystem.cart_id == cart_id,
              CartSystem.system_variant_id == system_variant_id,
              CartSystemGlass.glass_type_id == glass_type_id,
          )
          .subquery()
    )

    # 2) Hangi kolonlara dokunacağımızı belirle
    update_cols = {}
    if update_1:
        update_cols[CartSystemGlass.glass_color_id_1] = glass_color_id_1
    if update_2:
        update_cols[CartSystemGlass.glass_color_id_2] = glass_color_id_2

    if not update_cols:
        return 0

    # 3) IN (subquery) ile güvenli bulk update
    updated = (
        db.query(CartSystemGlass)
          .filter(CartSystemGlass.id.in_(db.query(id_subq.c.id)))
          .update(update_cols, synchronize_session=False)
    )

    if commit:
        db.commit()
    else:
        db.flush()
    return int(updated or 0)




def bulk_update_all_glass_colors_in_project(
    db: Session,
    cart_id: UUID,
    update_1: bool,
    glass_color_id_1: Optional[UUID],
    update_2: bool,
    glass_color_id_2: Optional[UUID],
    *,
    commit: bool = True,
) -> dict:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    sys_update_cols = {}
    if update_1:
        sys_update_cols[CartSystemGlass.glass_color_id_1] = glass_color_id_1
    if update_2:
        sys_update_cols[CartSystemGlass.glass_color_id_2] = glass_color_id_2

    if not sys_update_cols:
        return {"system_updated": 0, "extra_updated": 0, "total": 0}

    sys_ids_subq = (
        db.query(CartSystemGlass.id)
          .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
          .filter(CartSystem.cart_id == cart_id)
          .subquery()
    )
    sys_updated = (
        db.query(CartSystemGlass)
          .filter(CartSystemGlass.id.in_(db.query(sys_ids_subq.c.id)))
          .update(sys_update_cols, synchronize_session=False)
    )

    if commit:
        db.commit()
    else:
        db.flush()
    return {
        "system_updated": int(sys_updated or 0),
        "extra_updated": 0,
        "total": int(sys_updated or 0),
    }





def bulk_update_glass_colors_by_type_in_project(
    db: Session,
    cart_id: UUID,
    glass_type_id: UUID,
    glass_color_id_1: Optional[UUID],
    glass_color_id_2: Optional[UUID],
    *,
    commit: bool = True,
) -> dict:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    sys_ids_subq = (
        db.query(CartSystemGlass.id)
          .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
          .filter(
              CartSystem.cart_id == cart_id,
              CartSystemGlass.glass_type_id == glass_type_id,
          )
          .subquery()
    )
    sys_updated = (
        db.query(CartSystemGlass)
          .filter(CartSystemGlass.id.in_(db.query(sys_ids_subq.c.id)))
          .update(
              {
                  CartSystemGlass.glass_color_id_1: glass_color_id_1,
                  CartSystemGlass.glass_color_id_2: glass_color_id_2,
              },
              synchronize_session=False,
          )
    )

    if commit:
        db.commit()
    else:
        db.flush()
    return {
        "system_updated": int(sys_updated or 0),
        "extra_updated": 0,
        "total": int(sys_updated or 0),
    }



# ------------------------------------------------------------
# Extra Profile CRUD
# ------------------------------------------------------------

def create_project_extra_profile(
    db: Session,
    cart_id: UUID,
    profile_id: UUID,
    cut_length_mm: float,
    cut_count: int,
    is_painted: Optional[bool] = False,
    profile_color_id: Optional[UUID] = None,
    profile_color_text: Optional[str] = None,
    unit_price: Optional[float] = None,
    *,
    commit: bool = True,
) -> LegacyExtraProfile:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    is_painted_val = bool(is_painted)
    resolved_unit_price = unit_price
    price_currency = "TRY"
    fx_rate_to_try = 1.0
    if resolved_unit_price is None:
        resolved_unit_price, price_currency, fx_rate_to_try = _resolve_project_profile_price_snapshot(
            db,
            cart,
            profile_id,
            is_painted=is_painted_val,
        )
    else:
        resolved_unit_price, price_currency, fx_rate_to_try = _manual_price_snapshot(resolved_unit_price)
    product = _get_or_publish_component_product(
        db,
        source_type="profile",
        source_id=profile_id,
    )
    profile = db.query(Profile).filter(Profile.id == profile_id).first()
    profile_unit_weight = getattr(profile, "birim_agirlik", None)
    total_weight_kg = calculate_profile_total_weight_kg(
        explicit_total_weight_kg=None,
        unit_weight=profile_unit_weight,
        cut_length_mm=cut_length_mm,
        cut_count=cut_count,
    )
    metadata = project_product_crud.normalize_project_product_metadata(
        {
            "schema_version": 1,
            "source_type": "profile",
            "cut_length_mm": cut_length_mm,
            "cut_count": cut_count,
            "total_weight_kg": (total_weight_kg if total_weight_kg > 0 else None),
            "profile_unit_weight": profile_unit_weight,
            "is_painted": is_painted_val,
            "profile_color_id": profile_color_id,
            "profile_color_text": profile_color_text,
        },
        product=product,
    )
    row_id = uuid4()
    row = CartProduct(
        id=row_id,
        cart_id=cart_id,
        product_id=product.id,
        product_variant_id=None,
        quantity=Decimal(str(cut_count)),
        unit_price=Decimal(str(resolved_unit_price)),
        price_currency=price_currency,
        fx_rate_to_try=Decimal(str(fx_rate_to_try)),
        note=None,
        component_metadata=metadata,
        migrated_from_type="extra_profile",
        migrated_from_id=row_id,
        is_active=True,
        order_index=project_product_crud.get_next_project_product_order_index(db, cart_id=cart_id),
        **project_product_crud.build_project_product_snapshot_fields(product=product, variant=None),
    )
    for field_name, value in project_product_crud.build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=None,
        quantity=Decimal(str(cut_count)),
        metadata=metadata,
    ).items():
        setattr(row, field_name, value)
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
    )
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def update_project_extra_profile(
    db: Session,
    extra_id: UUID,
    cut_length_mm: Optional[float] = None,
    cut_count: Optional[int] = None,
    # NEW 👇
    is_painted: Optional[bool] = None,
    profile_color_id: Optional[UUID] = None,
    profile_color_text: Optional[str] = None,
    unit_price: Optional[float] = None,
) -> Optional[LegacyExtraProfile]:
    raise ValueError("Legacy extra profile rows were removed")



def delete_project_extra_profile(
    db: Session,
    extra_id: UUID
) -> bool:
    raise ValueError("Legacy extra profile rows were removed")

# ------------------------------------------------------------
# Extra Glass CRUD
# ------------------------------------------------------------

def create_project_extra_glass(
    db: Session,
    cart_id: UUID,
    glass_type_id: UUID,
    width_mm: float,
    height_mm: float,
    count: int,
    unit_price: Optional[float] = None,
    # 🔁 Çift cam rengi (opsiyonel)
    glass_color_id_1: Optional[UUID] = None,
    glass_color_1: Optional[str] = None,
    glass_color_id_2: Optional[UUID] = None,
    glass_color_2: Optional[str] = None,
) -> LegacyExtraGlass:
    raise ValueError("Legacy extra glass rows were removed")


# SENTINEL ile "parametre hiç verilmedi" / "None ile temizle" ayrımı
_SENTINEL = object()

def update_project_extra_glass(
    db: Session,
    extra_id: UUID,
    width_mm: Optional[float] = None,
    height_mm: Optional[float] = None,
    count: Optional[int] = None,
    unit_price: Optional[float] = None,
    # 🔁 Çift cam rengi: None => temizle, SENTINEL => dokunma
    glass_color_id_1: Any = _SENTINEL,
    glass_color_1: Any = _SENTINEL,
    glass_color_id_2: Any = _SENTINEL,
    glass_color_2: Any = _SENTINEL,
) -> Optional[LegacyExtraGlass]:
    raise ValueError("Legacy extra glass rows were removed")




def delete_project_extra_glass(
    db: Session,
    extra_id: UUID
) -> bool:
    raise ValueError("Legacy extra glass rows were removed")

# ------------------------------------------------------------
# Extra Material CRUD
# ------------------------------------------------------------

def create_project_extra_material(
    db: Session,
    cart_id: UUID,
    material_id: UUID,
    count: int,
    variant_key: Optional[str] = None,
    cut_length_mm: Optional[float] = None,
    unit_price: Optional[float] = None,
    *,
    commit: bool = True,
) -> LegacyExtraMaterial:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    material = _get_other_material_or_raise(db, material_id)
    normalized_variant_key, _ = _validate_other_material_project_inputs(
        db,
        material=material,
        variant_key=variant_key,
        cut_length_mm=cut_length_mm,
        context_path="extra_material",
    )

    resolved_unit_price = unit_price
    price_currency = "TRY"
    fx_rate_to_try = 1.0
    if resolved_unit_price is None:
        resolved_unit_price, price_currency, fx_rate_to_try = _resolve_project_material_price_snapshot(
            db,
            cart,
            material_id,
            variant_key=normalized_variant_key,
        )
    else:
        resolved_unit_price, price_currency, fx_rate_to_try = _manual_price_snapshot(resolved_unit_price)
    product = _get_or_publish_component_product(
        db,
        source_type="other_material",
        source_id=material_id,
    )
    metadata = project_product_crud.normalize_project_product_metadata(
        {
            "schema_version": 1,
            "source_type": "other_material",
            "count": count,
            "variant_key": normalized_variant_key,
            "cut_length_mm": cut_length_mm,
        },
        product=product,
    )
    row_id = uuid4()
    row = CartProduct(
        id=row_id,
        cart_id=cart_id,
        product_id=product.id,
        product_variant_id=None,
        quantity=Decimal(str(count)),
        unit_price=Decimal(str(resolved_unit_price)),
        price_currency=price_currency,
        fx_rate_to_try=Decimal(str(fx_rate_to_try)),
        note=None,
        component_metadata=metadata,
        migrated_from_type="extra_material",
        migrated_from_id=row_id,
        is_active=True,
        order_index=project_product_crud.get_next_project_product_order_index(db, cart_id=cart_id),
        **project_product_crud.build_project_product_snapshot_fields(product=product, variant=None),
    )
    for field_name, value in project_product_crud.build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=None,
        quantity=Decimal(str(count)),
        metadata=metadata,
    ).items():
        setattr(row, field_name, value)
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
    )
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row



def update_project_extra_material(
    db: Session,
    extra_id: UUID,
    count: Optional[int] = None,
    variant_key: Optional[str] = None,
    cut_length_mm: Optional[float] = None,
    unit_price: Optional[float] = None,
) -> Optional[LegacyExtraMaterial]:
    extra = (
        db.query(CartProduct)
        .join(Product, Product.id == CartProduct.product_id)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_material",
            Product.source_type == "other_material",
        )
        .first()
    )
    if extra is None:
        return None
    cart = db.query(Cart).filter(Cart.id == extra.cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    material = _get_other_material_or_raise(db, extra.product.source_id)
    existing_metadata = getattr(extra, "component_metadata", None) or {}
    next_count = int(extra.quantity if count is None else count)
    next_cut_length_mm = existing_metadata.get("cut_length_mm") if cut_length_mm is None else cut_length_mm
    next_variant_key_raw = existing_metadata.get("variant_key") if variant_key is None else variant_key
    normalized_variant_key, _ = _validate_other_material_project_inputs(
        db,
        material=material,
        variant_key=next_variant_key_raw,
        cut_length_mm=next_cut_length_mm,
        context_path="extra_material",
    )

    extra.quantity = Decimal(str(next_count))
    extra.component_metadata = project_product_crud.normalize_project_product_metadata(
        {
            **existing_metadata,
            "schema_version": 1,
            "source_type": "other_material",
            "count": next_count,
            "variant_key": normalized_variant_key,
            "cut_length_mm": next_cut_length_mm,
        },
        product=extra.product,
    )
    if unit_price is not None:
        extra.unit_price, extra.price_currency, extra.fx_rate_to_try = _manual_price_snapshot(unit_price)
    else:
        extra.unit_price, extra.price_currency, extra.fx_rate_to_try = _resolve_project_material_price_snapshot(
            db,
            cart,
            extra.product.source_id,
            variant_key=normalized_variant_key,
        )
    project_product_crud.sync_project_product_inventory_snapshot_row(
        db,
        row=extra,
        product=extra.product,
        variant=None,
        preserve_existing_binding=False,
    )
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=extra,
        product=extra.product,
        preserve_existing_when_unresolved=(
            str(getattr(extra, "resolution_state", "active") or "active") == "auto_removed"
            or not bool(getattr(extra, "is_active", True))
        ),
    )
    db.commit()
    db.refresh(extra)
    return extra



def delete_project_extra_material(
    db: Session,
    extra_id: UUID
) -> bool:
    extra = (
        db.query(CartProduct)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_material",
        )
        .first()
    )
    if extra is None:
        return False
    cart = db.query(Cart).filter(Cart.id == extra.cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    deleted = (
        db.query(CartProduct)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_material",
        )
        .delete()
    )
    db.commit()
    return bool(deleted)

# ------------------------------------------------------------
# Extra Remote CRUD
# ------------------------------------------------------------
def create_project_extra_remote(
    db: Session,
    cart_id: UUID,
    remote_id: UUID,
    count: int,
    unit_price: Optional[float] = None,
    *,
    commit: bool = True,
) -> LegacyExtraRemote:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    resolved_unit_price = unit_price
    price_currency = "TRY"
    fx_rate_to_try = 1.0
    if resolved_unit_price is None:
        resolved_unit_price, price_currency, fx_rate_to_try = _resolve_project_remote_price_snapshot(
            db,
            cart,
            remote_id,
        )
    else:
        resolved_unit_price, price_currency, fx_rate_to_try = _manual_price_snapshot(resolved_unit_price)
    product = _get_or_publish_component_product(
        db,
        source_type="remote",
        source_id=remote_id,
    )
    metadata = project_product_crud.normalize_project_product_metadata(
        {
            "schema_version": 1,
            "source_type": "remote",
            "count": count,
        },
        product=product,
    )
    row_id = uuid4()
    row = CartProduct(
        id=row_id,
        cart_id=cart_id,
        product_id=product.id,
        product_variant_id=None,
        quantity=Decimal(str(count)),
        unit_price=Decimal(str(resolved_unit_price)),
        price_currency=price_currency,
        fx_rate_to_try=Decimal(str(fx_rate_to_try)),
        note=None,
        component_metadata=metadata,
        migrated_from_type="extra_remote",
        migrated_from_id=row_id,
        is_active=True,
        order_index=project_product_crud.get_next_project_product_order_index(db, cart_id=cart_id),
        **project_product_crud.build_project_product_snapshot_fields(product=product, variant=None),
    )
    for field_name, value in project_product_crud.build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=None,
        quantity=Decimal(str(count)),
        metadata=metadata,
    ).items():
        setattr(row, field_name, value)
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
    )
    db.add(row)
    if commit:
        db.commit()
        db.refresh(row)
    else:
        db.flush()
    return row


def update_project_extra_remote(
    db: Session,
    extra_id: UUID,
    count: Optional[int] = None,
    unit_price: Optional[float] = None,
) -> Optional[LegacyExtraRemote]:
    extra = (
        db.query(CartProduct)
        .join(Product, Product.id == CartProduct.product_id)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_remote",
            Product.source_type == "remote",
        )
        .first()
    )
    if extra is None:
        return None
    cart = db.query(Cart).filter(Cart.id == extra.cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)
    next_count = int(extra.quantity if count is None else count)
    extra.quantity = Decimal(str(next_count))
    extra.component_metadata = project_product_crud.normalize_project_product_metadata(
        {
            **(getattr(extra, "component_metadata", None) or {}),
            "schema_version": 1,
            "source_type": "remote",
            "count": next_count,
        },
        product=extra.product,
    )
    if unit_price is not None:
        extra.unit_price, extra.price_currency, extra.fx_rate_to_try = _manual_price_snapshot(unit_price)
    else:
        extra.unit_price, extra.price_currency, extra.fx_rate_to_try = _resolve_project_remote_price_snapshot(
            db,
            cart,
            extra.product.source_id,
        )
    project_product_crud.sync_project_product_inventory_snapshot_row(
        db,
        row=extra,
        product=extra.product,
        variant=None,
        preserve_existing_binding=False,
    )
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=extra,
        product=extra.product,
        preserve_existing_when_unresolved=(
            str(getattr(extra, "resolution_state", "active") or "active") == "auto_removed"
            or not bool(getattr(extra, "is_active", True))
        ),
    )
    db.commit()
    db.refresh(extra)
    return extra


def delete_project_extra_remote(
    db: Session,
    extra_id: UUID
) -> bool:
    extra = (
        db.query(CartProduct)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_remote",
        )
        .first()
    )
    if extra is None:
        return False
    cart = db.query(Cart).filter(Cart.id == extra.cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    deleted = (
        db.query(CartProduct)
        .filter(
            CartProduct.id == extra_id,
            CartProduct.migrated_from_type == "extra_remote",
        )
        .delete()
    )
    db.commit()
    return bool(deleted)


def list_project_extra_remotes(db: Session, cart_id: UUID) -> List[LegacyExtraRemote]:
    return (
        db.query(CartProduct)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.migrated_from_type == "extra_remote",
        )
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )

# ------------------------------------------------------------
# Listeler
# ------------------------------------------------------------

def list_project_extra_profiles(db: Session, cart_id: UUID) -> List[LegacyExtraProfile]:
    return []

def list_project_extra_glasses(db: Session, cart_id: UUID) -> List[LegacyExtraGlass]:
    return []

def list_project_extra_materials(db: Session, cart_id: UUID) -> List[LegacyExtraMaterial]:
    return list(_list_project_extra_material_rows(db, cart_id=cart_id))

# ------------------------------------------------------------
# CartSystem güncelle/sil
# ------------------------------------------------------------

def update_project_system(
    db: Session,
    cart_id: UUID,
    cart_system_id: UUID,
    payload: SystemRequirement,
    *,
    commit: bool = True,
) -> Optional[CartSystem]:
    """
    Belirli bir project_system kaydını günceller (ölçüler ve içerik).
    """
    ps = (
        db.query(CartSystem)
          .filter(
             CartSystem.id == cart_system_id,
             CartSystem.cart_id == cart_id
          )
          .first()
    )
    if not ps:
        return None  # 🔧 önce None kontrolü
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if not cart:
        raise ValueError("Cart not found")
    assert_project_editable(cart)

    # Temel alanlar + variable_values önceliği
    var_map, w_val, h_val, q_val = _normalize_vars_and_dimensions(
        getattr(payload, "variable_values", None),
        getattr(payload, "width_mm", None),
        getattr(payload, "height_mm", None),
        getattr(payload, "quantity", None),
    )
    ps.width_mm = w_val
    ps.height_mm = h_val
    ps.quantity = q_val
    ps.variable_values = var_map
    ps.inclusion_config = normalize_project_system_inclusion_config(getattr(payload, "inclusion_config", None))
    bind_project_system_lineage(
        db,
        project_system=ps,
        source_kind=getattr(ps, "source_kind", None) or "local",
    )

    # Önce mevcut child kayıtları sil
    db.query(CartSystemProfile).filter(CartSystemProfile.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemGlass).filter(CartSystemGlass.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemMaterial).filter(CartSystemMaterial.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemRemote).filter(CartSystemRemote.cart_system_id == cart_system_id).delete(synchronize_session=False)
    _populate_project_system_children(
        db,
        cart=cart,
        project_system=ps,
        system_requirement=payload,
        material_context_path="system_material",
        allow_db_variant_fallback=False,
    )

    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(ps)
    return ps


def update_project_system_inclusion(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
    inclusion_config: Any,
    commit: bool = True,
) -> Optional[CartSystem]:
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    project_system = (
        db.query(CartSystem)
        .options(
            selectinload(CartSystem.profiles),
            selectinload(CartSystem.glasses),
            selectinload(CartSystem.materials),
            selectinload(CartSystem.remotes),
        )
        .filter(
            CartSystem.id == cart_system_id,
            CartSystem.cart_id == cart_id,
        )
        .first()
    )
    if project_system is None:
        return None

    _sync_project_system_children_inclusion_flags(
        db,
        cart=cart,
        project_system=project_system,
        inclusion_config=inclusion_config,
    )
    if commit:
        db.commit()
    else:
        db.flush()
    db.refresh(project_system)
    return project_system



def delete_project_system(
    db: Session,
    cart_id: UUID,
    cart_system_id: UUID,
    *,
    commit: bool = True,
) -> bool:
    """
    Belirli bir project_system kaydını ve ilgili alt kayıtları siler.
    """
    cart = _get_project_or_raise(db, cart_id)
    assert_project_editable(cart)

    # Child kayıtları sil
    db.query(CartSystemProfile).filter(CartSystemProfile.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemGlass).filter(CartSystemGlass.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemMaterial).filter(CartSystemMaterial.cart_system_id == cart_system_id).delete(synchronize_session=False)
    db.query(CartSystemRemote).filter(CartSystemRemote.cart_system_id == cart_system_id).delete(synchronize_session=False)  # 🆕

    # CartSystem kaydını sil
    deleted = (
        db.query(CartSystem)
          .filter(
             CartSystem.id == cart_system_id,
             CartSystem.cart_id == cart_id
          )
          .delete()
    )
    if commit:
        db.commit()
    else:
        db.flush()
    return bool(deleted)
