from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session, selectinload

from app.crud import cart as project_crud
from app.crud import cart_product as project_product_crud
from app.models.color import Color
from app.models.customer import Customer
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_product import CartProduct
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.cart_variant_profile_allowed_length import CartVariantProfileAllowedLength
from app.models.cart_variant_profile_allowed_length_setting import CartVariantProfileAllowedLengthSetting
from app.models.remote import Remote
from app.models.system import System, SystemVariant
from app.models.system_variant_profile_allowed_length import SystemVariantProfileAllowedLength
from app.models.system_variant_profile_allowed_length_setting import SystemVariantProfileAllowedLengthSetting
from app.schemas.cart import (
    ExtraGlassDetailed,
    ExtraProfileDetailed,
    ExtraRemoteDetailed,
    GlassInCartOut,
    MaterialInCartOut,
    ProfileInCartOut,
    CartRequirementsDetailedOut,
    RemoteInCartOut,
    SystemInCartOut,
)
from app.services.other_materials import hydrate_other_material_mode
from app.services.pricing import get_effective_price_list, get_project_effective_price_pair


@dataclass
class CartRequirementContext:
    cart: Cart
    customer: Customer | None
    project_systems: list[CartSystem]
    effective_price_list: object
    available_by_profile: dict[UUID, list[int]]
    profile_cache: dict[UUID, Profile]
    variant_allowed: dict[tuple[UUID, UUID], list[int]]
    variant_mode: dict[tuple[UUID, UUID], str]
    project_overrides: dict[tuple[UUID, UUID], list[int]]
    last_content_change_at: datetime | None
    synced_utc: datetime | None
    include_inactive: bool

    def is_stock_fresh(self, item_updated_at: Optional[datetime]) -> bool:
        if self.synced_utc is None:
            return False
        updated_utc = project_crud._as_utc(item_updated_at)  # noqa: SLF001
        if updated_utc is None:
            return False
        return updated_utc <= self.synced_utc


def _load_project_systems(db: Session, *, cart_id: UUID) -> list[CartSystem]:
    return (
        db.query(CartSystem)
        .options(
            selectinload(CartSystem.glasses).selectinload(CartSystemGlass.glass_type),
            selectinload(CartSystem.profiles),
            selectinload(CartSystem.materials),
            selectinload(CartSystem.remotes),
        )
        .filter(CartSystem.cart_id == cart_id)
        .order_by(CartSystem.created_at.desc(), CartSystem.id.desc())
        .all()
    )


def _load_profile_length_maps(
    db: Session,
    *,
    project_systems: list[CartSystem],
    include_inactive: bool,
) -> tuple[set[UUID], dict[UUID, list[int]], dict[UUID, Profile]]:
    ps_ids = [ps.id for ps in project_systems]
    profile_ids: set[UUID] = set()
    if ps_ids:
        query = (
            db.query(CartSystemProfile.profile_id)
            .filter(CartSystemProfile.cart_system_id.in_(ps_ids))
        )
        if not include_inactive:
            query = query.filter(CartSystemProfile.is_cart_active == True)  # noqa: E712
        profile_ids = {row[0] for row in query.distinct().all()}

    available_by_profile: dict[UUID, list[int]] = {}
    profile_cache: dict[UUID, Profile] = {}
    if not profile_ids:
        return profile_ids, available_by_profile, profile_cache

    profile_rows = (
        db.query(Profile)
        .filter(Profile.id.in_(profile_ids), Profile.is_deleted == False)  # noqa: E712
        .all()
    )
    profile_cache = {row.id: row for row in profile_rows}

    rows = (
        db.query(ProfileLength.profile_id, ProfileLength.length_mm)
        .filter(
            ProfileLength.profile_id.in_(profile_ids),
            ProfileLength.is_active == True,  # noqa: E712
        )
        .all()
    )
    for profile_id, length_mm in rows:
        available_by_profile.setdefault(profile_id, []).append(int(length_mm))
    for profile_id, lengths in list(available_by_profile.items()):
        available_by_profile[profile_id] = sorted(set(lengths))
    return profile_ids, available_by_profile, profile_cache


def _load_allowed_length_maps(
    db: Session,
    *,
    cart_id: UUID,
    project_systems: list[CartSystem],
    profile_ids: set[UUID],
) -> tuple[dict[tuple[UUID, UUID], list[int]], dict[tuple[UUID, UUID], str], dict[tuple[UUID, UUID], list[int]]]:
    variant_ids = {ps.system_variant_id for ps in project_systems if getattr(ps, "system_variant_id", None)}
    variant_allowed: dict[tuple[UUID, UUID], list[int]] = {}
    variant_mode: dict[tuple[UUID, UUID], str] = {}
    project_overrides: dict[tuple[UUID, UUID], list[int]] = {}

    if not variant_ids or not profile_ids:
        return variant_allowed, variant_mode, project_overrides

    rows = (
        db.query(
            SystemVariantProfileAllowedLength.system_variant_id,
            ProfileLength.profile_id,
            ProfileLength.length_mm,
        )
        .join(ProfileLength, SystemVariantProfileAllowedLength.profile_length_id == ProfileLength.id)
        .filter(
            SystemVariantProfileAllowedLength.system_variant_id.in_(variant_ids),
            ProfileLength.profile_id.in_(profile_ids),
            ProfileLength.is_active == True,  # noqa: E712
        )
        .all()
    )
    for variant_id, profile_id, length_mm in rows:
        variant_allowed.setdefault((variant_id, profile_id), []).append(int(length_mm))
    for key, lengths in list(variant_allowed.items()):
        variant_allowed[key] = sorted(set(lengths))

    settings = (
        db.query(
            SystemVariantProfileAllowedLengthSetting.system_variant_id,
            SystemVariantProfileAllowedLengthSetting.profile_id,
            SystemVariantProfileAllowedLengthSetting.mode,
        )
        .filter(
            SystemVariantProfileAllowedLengthSetting.system_variant_id.in_(variant_ids),
            SystemVariantProfileAllowedLengthSetting.profile_id.in_(profile_ids),
        )
        .all()
    )
    variant_mode = {(variant_id, profile_id): str(mode) for variant_id, profile_id, mode in settings}

    rows = (
        db.query(
            CartVariantProfileAllowedLength.system_variant_id,
            ProfileLength.profile_id,
            ProfileLength.length_mm,
        )
        .join(ProfileLength, CartVariantProfileAllowedLength.profile_length_id == ProfileLength.id)
        .filter(
            CartVariantProfileAllowedLength.cart_id == cart_id,
            CartVariantProfileAllowedLength.system_variant_id.in_(variant_ids),
            ProfileLength.profile_id.in_(profile_ids),
            ProfileLength.is_active == True,  # noqa: E712
        )
        .all()
    )
    for variant_id, profile_id, length_mm in rows:
        project_overrides.setdefault((variant_id, profile_id), []).append(int(length_mm))
    for key, lengths in list(project_overrides.items()):
        project_overrides[key] = sorted(set(lengths))

    settings = (
        db.query(
            CartVariantProfileAllowedLengthSetting.system_variant_id,
            CartVariantProfileAllowedLengthSetting.profile_id,
            CartVariantProfileAllowedLengthSetting.mode,
        )
        .filter(
            CartVariantProfileAllowedLengthSetting.cart_id == cart_id,
            CartVariantProfileAllowedLengthSetting.system_variant_id.in_(variant_ids),
            CartVariantProfileAllowedLengthSetting.profile_id.in_(profile_ids),
        )
        .all()
    )
    for variant_id, profile_id, mode in settings:
        mode_str = str(mode)
        key = (variant_id, profile_id)
        if mode_str == "NONE":
            project_overrides[key] = []
        elif mode_str == "INHERIT":
            project_overrides.pop(key, None)
        elif mode_str == "SUBSET":
            project_overrides.setdefault(key, [])

    return variant_allowed, variant_mode, project_overrides


def _load_context(
    db: Session,
    *,
    cart_id: UUID,
    include_inactive: bool,
) -> CartRequirementContext:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")

    project_systems = _load_project_systems(db, cart_id=cart_id)
    profile_ids, available_by_profile, profile_cache = _load_profile_length_maps(
        db,
        project_systems=project_systems,
        include_inactive=include_inactive,
    )
    variant_allowed, variant_mode, project_overrides = _load_allowed_length_maps(
        db,
        cart_id=cart_id,
        project_systems=project_systems,
        profile_ids=profile_ids,
    )

    return CartRequirementContext(
        cart=cart,
        customer=db.query(Customer).filter(Customer.id == cart.customer_id).first(),
        project_systems=project_systems,
        effective_price_list=get_effective_price_list(
            db,
            customer_id=cart.customer_id,
            dealer_id=cart.created_by,
        ),
        available_by_profile=available_by_profile,
        profile_cache=profile_cache,
        variant_allowed=variant_allowed,
        variant_mode=variant_mode,
        project_overrides=project_overrides,
        last_content_change_at=project_crud._get_project_last_content_change_at(db, cart=cart),  # noqa: SLF001
        synced_utc=project_crud._as_utc(getattr(cart, "stock_last_synced_at", None)),  # noqa: SLF001
        include_inactive=include_inactive,
    )


def _build_system_rows(
    db: Session,
    *,
    ctx: CartRequirementContext,
) -> tuple[list[SystemInCartOut], list[bool], bool]:
    result_systems: list[SystemInCartOut] = []
    project_active_item_freshness_flags: list[bool] = []
    expected_profile_deductions_required = False

    for project_system in ctx.project_systems:
        variant = db.query(SystemVariant).filter(SystemVariant.id == project_system.system_variant_id).first()
        system = db.query(System).filter(System.id == variant.system_id).first()

        profiles_query = db.query(CartSystemProfile).filter(
            CartSystemProfile.cart_system_id == project_system.id
        )
        if not ctx.include_inactive:
            profiles_query = profiles_query.filter(CartSystemProfile.is_cart_active == True)  # noqa: E712
        profiles_raw = profiles_query.all()
        profiles: list[ProfileInCartOut] = []
        system_item_freshness_flags: list[bool] = []

        for profile_row in profiles_raw:
            available_lengths = ctx.available_by_profile.get(profile_row.profile_id, [])
            profile_obj = ctx.profile_cache.get(profile_row.profile_id)
            press_price, painted_price, _ = get_project_effective_price_pair(
                db,
                ctx.cart,
                profile_obj,
                price_list=ctx.effective_price_list,
                fallback_zero=True,
            )

            color_obj = None
            if getattr(profile_row, "profile_color_id", None):
                color_obj = db.query(Color).filter(Color.id == profile_row.profile_color_id).first()

            key = (project_system.system_variant_id, profile_row.profile_id)
            mode = ctx.variant_mode.get(key)
            if mode == "NONE":
                variant_allowed_lengths = []
            elif mode == "SUBSET":
                variant_allowed_lengths = ctx.variant_allowed.get(key, [])
            elif mode == "ALL":
                variant_allowed_lengths = available_lengths
            else:
                variant_allowed_lengths = ctx.variant_allowed.get(key, available_lengths)

            override_lengths = ctx.project_overrides.get(key)
            effective_lengths = override_lengths if override_lengths is not None else variant_allowed_lengths
            row_fresh = ctx.is_stock_fresh(getattr(profile_row, "updated_at", None))
            row_is_active = bool(getattr(profile_row, "is_cart_active", True))
            row_cut_count = int(getattr(profile_row, "cut_count", 0) or 0)
            system_item_freshness_flags.append(row_fresh)
            if row_is_active:
                project_active_item_freshness_flags.append(row_fresh)
            if row_is_active and row_cut_count > 0:
                expected_profile_deductions_required = True

                profiles.append(
                    ProfileInCartOut(
                        id=profile_row.id,
                        template_id=getattr(profile_row, "profile_template_id", None),
                        profile_id=profile_row.profile_id,
                        cut_length_mm=profile_row.cut_length_mm,
                        cut_count=row_cut_count,
                        total_weight_kg=(
                            float(profile_row.total_weight_kg)
                            if profile_row.total_weight_kg is not None
                            else None
                        ),
                        order_index=profile_row.order_index,
                        is_painted=bool(getattr(profile_row, "is_painted", False)),
                        profile_color_id=getattr(profile_row, "profile_color_id", None),
                        profile_color_text=getattr(profile_row, "profile_color_text", None),
                    genel_fiyat=False,
                    press_fiyat=float(press_price if press_price is not None else 0.0),
                    boyali_fiyat=float(painted_price if painted_price is not None else 0.0),
                    stok_guncel=row_fresh,
                    is_cart_active=row_is_active,
                    profile=profile_obj,
                    variant_allowed_lengths_mm=variant_allowed_lengths,
                    project_allowed_lengths_mm=override_lengths,
                    effective_allowed_lengths_mm=effective_lengths,
                    profile_color_obj=color_obj,
                    pdf=project_crud._pdf_from_obj(profile_row),  # noqa: SLF001
                )
            )

        glasses_query = db.query(CartSystemGlass).filter(
            CartSystemGlass.cart_system_id == project_system.id
        )
        if not ctx.include_inactive:
            glasses_query = glasses_query.filter(CartSystemGlass.is_cart_active == True)  # noqa: E712
        glasses_raw = glasses_query.all()
        glasses: list[GlassInCartOut] = []
        for glass_row in glasses_raw:
            color_obj_1 = None
            color_obj_2 = None
            if getattr(glass_row, "glass_color_id_1", None):
                color_obj_1 = db.query(Color).filter(Color.id == glass_row.glass_color_id_1).first()
            if getattr(glass_row, "glass_color_id_2", None):
                color_obj_2 = db.query(Color).filter(Color.id == glass_row.glass_color_id_2).first()
            glass_type_obj = db.query(GlassType).filter(GlassType.id == glass_row.glass_type_id).first()
            area_m2 = float(glass_row.area_m2) if glass_row.area_m2 is not None else None
            row_fresh = ctx.is_stock_fresh(getattr(glass_row, "updated_at", None))
            row_is_active = bool(getattr(glass_row, "is_cart_active", True))
            system_item_freshness_flags.append(row_fresh)
            if row_is_active:
                project_active_item_freshness_flags.append(row_fresh)

            glasses.append(
                GlassInCartOut(
                    id=glass_row.id,
                    template_id=getattr(glass_row, "glass_template_id", None),
                    glass_type_id=glass_row.glass_type_id,
                    width_mm=float(glass_row.width_mm),
                    height_mm=float(glass_row.height_mm),
                    count=glass_row.count,
                    area_m2=area_m2,
                    order_index=glass_row.order_index,
                    is_cart_active=row_is_active,
                    stok_guncel=row_fresh,
                    glass_type=glass_type_obj,
                    glass_color_id_1=getattr(glass_row, "glass_color_id_1", None),
                    glass_color_1=getattr(glass_row, "glass_color_text_1", None),
                    glass_color_obj_1=color_obj_1,
                    glass_color_id_2=getattr(glass_row, "glass_color_id_2", None),
                    glass_color_2=getattr(glass_row, "glass_color_text_2", None),
                    glass_color_obj_2=color_obj_2,
                    belirtec_1_value=getattr(glass_row, "belirtec_1_value", None),
                    belirtec_2_value=getattr(glass_row, "belirtec_2_value", None),
                    pdf=project_crud._pdf_from_obj(glass_row),  # noqa: SLF001
                )
            )

        materials_query = db.query(CartSystemMaterial).filter(
            CartSystemMaterial.cart_system_id == project_system.id
        )
        if not ctx.include_inactive:
            materials_query = materials_query.filter(CartSystemMaterial.is_cart_active == True)  # noqa: E712
        materials_raw = materials_query.all()
        materials: list[MaterialInCartOut] = []
        for material_row in materials_raw:
            row_fresh = ctx.is_stock_fresh(getattr(material_row, "updated_at", None))
            row_is_active = bool(getattr(material_row, "is_cart_active", True))
            materials.append(
                MaterialInCartOut(
                    id=material_row.id,
                    template_id=getattr(material_row, "material_template_id", None),
                    material_id=material_row.material_id,
                    cut_length_mm=material_row.cut_length_mm,
                    count=material_row.count,
                    unit_price=float(material_row.unit_price) if material_row.unit_price is not None else None,
                    type=material_row.type,
                    piece_length_mm=material_row.piece_length_mm,
                    variant_key=material_row.variant_key,
                    optimization_result=material_row.optimization_result,
                    order_index=material_row.order_index,
                    is_cart_active=row_is_active,
                    stok_guncel=row_fresh,
                    material=hydrate_other_material_mode(
                        db.query(OtherMaterial).filter(OtherMaterial.id == material_row.material_id).first()
                    ),
                    pdf=project_crud._pdf_from_obj(material_row),  # noqa: SLF001
                )
            )
            system_item_freshness_flags.append(row_fresh)
            if row_is_active:
                project_active_item_freshness_flags.append(row_fresh)

        remotes_query = db.query(CartSystemRemote).filter(
            CartSystemRemote.cart_system_id == project_system.id
        )
        if not ctx.include_inactive:
            remotes_query = remotes_query.filter(CartSystemRemote.is_cart_active == True)  # noqa: E712
        remotes_raw = remotes_query.all()
        remotes: list[RemoteInCartOut] = []
        for remote_row in remotes_raw:
            remote_obj = db.query(Remote).filter(Remote.id == remote_row.remote_id).first()
            row_fresh = ctx.is_stock_fresh(getattr(remote_row, "updated_at", None))
            row_is_active = bool(getattr(remote_row, "is_cart_active", True))
            system_item_freshness_flags.append(row_fresh)
            if row_is_active:
                project_active_item_freshness_flags.append(row_fresh)
            remotes.append(
                RemoteInCartOut(
                    id=remote_row.id,
                    template_id=getattr(remote_row, "remote_template_id", None),
                    remote_id=remote_row.remote_id,
                    count=remote_row.count,
                    order_index=remote_row.order_index,
                    unit_price=float(remote_row.unit_price) if remote_row.unit_price is not None else None,
                    is_cart_active=row_is_active,
                    stok_guncel=row_fresh,
                    remote=remote_obj,
                    pdf=project_crud._pdf_from_obj(remote_row),  # noqa: SLF001
                )
            )

        result_systems.append(
            SystemInCartOut(
                cart_system_id=project_system.id,
                system_variant_id=project_system.system_variant_id,
                name=variant.name,
                system=system,
                width_mm=project_system.width_mm,
                height_mm=project_system.height_mm,
                quantity=project_system.quantity,
                variable_values=project_crud._variable_values_from_ps(project_system),  # noqa: SLF001
                inclusion_config=project_crud.normalize_project_system_inclusion_config(
                    getattr(project_system, "inclusion_config", None)
                ),
                profiles=profiles,
                glasses=glasses,
                materials=materials,
                remotes=remotes,
                stok_guncel=(
                    all(system_item_freshness_flags)
                    if system_item_freshness_flags
                    else ctx.is_stock_fresh(project_system.updated_at)
                ),
            )
        )

    return result_systems, project_active_item_freshness_flags, expected_profile_deductions_required


def _build_extra_rows(
    db: Session,
    *,
    ctx: CartRequirementContext,
    project_active_item_freshness_flags: list[bool],
) -> tuple[list[dict], list[ExtraProfileDetailed], list[ExtraGlassDetailed], list[ExtraRemoteDetailed]]:
    del db, ctx, project_active_item_freshness_flags
    return [], [], [], []


def build_project_requirements_detailed(
    db: Session,
    *,
    cart_id: UUID,
    include_inactive: bool = False,
) -> CartRequirementsDetailedOut:
    ctx = _load_context(
        db,
        cart_id=cart_id,
        include_inactive=include_inactive,
    )
    product_payload = project_product_crud.get_project_products(db, cart_id)
    systems, project_active_item_freshness_flags, expected_profile_deductions_required = _build_system_rows(
        db,
        ctx=ctx,
    )
    extra_requirements, extra_profiles, extra_glasses, extra_remotes = _build_extra_rows(
        db,
        ctx=ctx,
        project_active_item_freshness_flags=project_active_item_freshness_flags,
    )

    deduction_rows = (
        db.query(CartProfileDeduction.updated_at)
        .filter(CartProfileDeduction.cart_id == cart_id)
        .all()
    )
    if expected_profile_deductions_required:
        deductions_fresh = bool(deduction_rows) and all(
            ctx.is_stock_fresh(row[0]) for row in deduction_rows
        )
    else:
        deductions_fresh = True

    project_stock_fresh = (
        bool(ctx.synced_utc is not None)
        and deductions_fresh
        and all(project_active_item_freshness_flags)
    )

    return CartRequirementsDetailedOut(
        id=ctx.cart.id,
        customer=ctx.customer,
        profile_color=ctx.cart.profile_color,
        glass_color=ctx.cart.glass_color,
        press_price=float(ctx.cart.press_price) if ctx.cart.press_price is not None else None,
        painted_price=float(ctx.cart.painted_price) if ctx.cart.painted_price is not None else None,
        use_cart_override=bool(getattr(ctx.cart, "use_cart_override", False)),
        price_stale=bool(getattr(ctx.cart, "price_stale", False)),
        price_last_synced_at=getattr(ctx.cart, "price_last_synced_at", None),
        stok_guncel=project_stock_fresh,
        stok_son_guncelleme_tarihi=ctx.last_content_change_at,
        systems=systems,
        products=product_payload.items,
        products_total=product_payload.total_price,
        extra_requirements=extra_requirements,
        extra_profiles=extra_profiles,
        extra_glasses=extra_glasses,
        extra_remotes=extra_remotes,
    )
