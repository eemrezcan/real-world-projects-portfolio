# app/models/cart.py

import uuid
from sqlalchemy import Column, String, Numeric, Integer, ForeignKey, UniqueConstraint, Index, Boolean, Date, case
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PGUUID, TIMESTAMP, JSONB
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.sql import func,expression
from sqlalchemy.orm import relationship, synonym
from app.models.color import Color
from app.models.app_user import AppUser
from app.db.base import Base


class Cart(Base):
    __tablename__ = "cart"

    __table_args__ = (
        UniqueConstraint('created_by', 'cart_code', name='uq_cart_owner_code'),
        Index('ix_cart_created_by', 'created_by'),
    )

    id             = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_code   = Column("cart_code", String(50), nullable=False)
    # YENİ
    customer_id    = Column(
        PGUUID(as_uuid=True),
        ForeignKey("customer.id", ondelete="SET NULL"),
        nullable=True
    )
    cart_name   = Column("cart_name", String(100), nullable=False)
    created_by     = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id"), nullable=False)
    folder_id      = Column(PGUUID(as_uuid=True), ForeignKey("cart_folder.id", ondelete="SET NULL"), nullable=True)

    # Üst bilgi fiyat alanları (opsiyonel)
    press_price    = Column(Numeric, nullable=True)
    painted_price  = Column(Numeric, nullable=True)
    use_cart_override = Column(Boolean, nullable=False, server_default=expression.false())
    price_stale = Column(Boolean, nullable=False, server_default=expression.false())
    price_last_synced_at = Column(TIMESTAMP(timezone=True), nullable=True)
    cart_revision = Column(Integer, nullable=False, server_default="0")

    # Cart lifecycle status (replaces teklif flag in public contract)
    cart_status        = Column(String(20), nullable=False, server_default="open")
    paint_status       = Column(String(50), nullable=False, server_default="durum belirtilmedi")
    glass_status       = Column(String(50), nullable=False, server_default="durum belirtilmedi")
    production_status  = Column(String(50), nullable=False, server_default="durum belirtilmedi")
    approval_date      = Column(TIMESTAMP(timezone=True), nullable=True)
    stock_last_synced_at = Column(TIMESTAMP(timezone=True), nullable=True)
    stock_last_sync_batch_id = Column(PGUUID(as_uuid=True), nullable=True)
    stock_last_sync_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)

    profile_color_id = Column(PGUUID(as_uuid=True), ForeignKey("color.id"), nullable=True)
    profile_color    = relationship("Color", foreign_keys=[profile_color_id])

    glass_color_id = Column(PGUUID(as_uuid=True), ForeignKey("color.id"), nullable=True)
    glass_color    = relationship("Color", foreign_keys=[glass_color_id])

    created_at     = Column(TIMESTAMP(timezone=True), server_default=func.now())
    updated_at     = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now())

    creator         = relationship("AppUser", back_populates="carts", foreign_keys=[created_by])
    folder          = relationship("CartFolder", back_populates="carts")
    order           = relationship(
        "Order",
        back_populates="cart",
        uselist=False,
        passive_deletes=True,
        cascade="all, delete-orphan",
    )
    systems         = relationship("CartSystem", back_populates="cart", cascade="all, delete-orphan")
    products        = relationship("CartProduct", back_populates="cart", cascade="all, delete-orphan")
    computed_systems = relationship("CartComputedSystem", back_populates="cart", cascade="all, delete-orphan")

    @hybrid_property
    def is_teklif(self) -> bool:
        # Legacy/internal semantic bridge:
        # draft(open/cancelled) -> True, approved -> False
        return str(self.cart_status or "open") != "approved"

    @is_teklif.setter
    def is_teklif(self, value: bool) -> None:
        self.cart_status = "open" if bool(value) else "approved"

    @is_teklif.expression
    def is_teklif(cls):
        return case((cls.cart_status == "approved", False), else_=True)

# 🔹 mevcut index
Index("ix_cart_customer", Cart.customer_id)

# 🔹 yeni indexler
Index("ix_cart_status", Cart.cart_status)
Index("ix_cart_approval_date", Cart.approval_date)

# ✅ filtre performansı için ek index'ler
Index("ix_cart_paint_status", Cart.paint_status)
Index("ix_cart_glass_status", Cart.glass_status)
Index("ix_cart_production_status", Cart.production_status)
Index("ix_cart_folder_id", Cart.folder_id)


class CartComputedSystem(Base):
    """Storage keeps legacy column names; public reads map terminal_subchild_id to subchild_id.

    Cleanup candidates remain internal-only until legacy runtime telemetry and consumer cutover
    confirm that candidate-token era rollback/audit data is no longer required.
    """

    __tablename__ = "cart_computed_system"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column("cart_id", PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    terminal_subchild_id = Column(PGUUID(as_uuid=True), nullable=False)
    catalog_snapshot_id = Column(String(96), nullable=True)
    # Internal-only storage fields until cleanup eligibility is proven.
    candidate_token_hash = Column(String(64), nullable=False)
    candidate_fingerprint = Column(String(80), nullable=False)
    computed_payload = Column(JSONB, nullable=False)
    client_context = Column(JSONB, nullable=True)
    submitted_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    cart = relationship("Cart", back_populates="computed_systems")
    submitted_by_user = relationship("AppUser", foreign_keys=[submitted_by])

    __table_args__ = (
        Index("ix_cart_computed_system_cart_id", "cart_id"),
        Index("ix_cart_computed_system_terminal_subchild_id", "terminal_subchild_id"),
        Index("ix_cart_computed_system_submitted_by", "submitted_by"),
    )


class CartSystem(Base):
    __tablename__ = "cart_system"

    id                = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id        = Column("cart_id", PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    subchild_id       = Column(PGUUID(as_uuid=True), ForeignKey("system_variant.id"), nullable=True)
    sort_index        = Column(Integer, nullable=False, server_default="0")
    system_variant_id = Column(PGUUID(as_uuid=True), ForeignKey("system_variant.id"), nullable=True)
    lineage_node_id   = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_lineage_node.id"),
        nullable=True,
        index=True,
    )
    parent_lineage_node_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_lineage_node.id"),
        nullable=True,
        index=True,
    )
    effective_cart_selection_target_lineage_node_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_lineage_node.id"),
        nullable=True,
        index=True,
    )
    ancestor_context_lineage_node_ids = Column(ARRAY(PGUUID(as_uuid=True)), nullable=True)
    same_source_group_id = Column(String(128), nullable=True, index=True)
    selection_revision = Column(Integer, nullable=False, server_default="0")
    pinned_lineage_revision = Column(Integer, nullable=True)
    effective_payload_digest = Column(String(80), nullable=True)
    application_mode = Column(String(32), nullable=True)
    source_kind       = Column(String(20), nullable=False, server_default="local")
    resolution_state  = Column(String(20), nullable=False, server_default="active")
    invalidation_reason_code = Column(String(100), nullable=True)
    width_mm          = Column(Numeric, nullable=True)
    height_mm         = Column(Numeric, nullable=True)
    quantity          = Column(Integer, nullable=True)
    variable_values   = Column(JSONB, nullable=True, server_default="{}")
    inclusion_config  = Column(JSONB, nullable=True, server_default=None)
    created_at        = Column(TIMESTAMP(timezone=True), server_default=func.now())
    updated_at        = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart   = relationship("Cart", back_populates="systems")
    profiles  = relationship("CartSystemProfile", back_populates="cart_system", cascade="all, delete-orphan")
    glasses   = relationship("CartSystemGlass", back_populates="cart_system", cascade="all, delete-orphan")
    materials = relationship("CartSystemMaterial", back_populates="cart_system", cascade="all, delete-orphan")
    remotes   = relationship("CartSystemRemote", back_populates="cart_system", cascade="all, delete-orphan")
    lineage_node = relationship("SystemLineageNode", foreign_keys=[lineage_node_id])
    parent_lineage_node = relationship("SystemLineageNode", foreign_keys=[parent_lineage_node_id])
    effective_cart_selection_target_lineage_node = relationship(
        "SystemLineageNode",
        foreign_keys=[effective_cart_selection_target_lineage_node_id],
    )


class CartSystemProfile(Base):
    __tablename__ = "cart_system_profile"

    id                 = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_system_id  = Column("cart_system_id", PGUUID(as_uuid=True), ForeignKey("cart_system.id", ondelete="CASCADE"), nullable=False)
    profile_id         = Column(PGUUID(as_uuid=True), ForeignKey("profile.id"), nullable=False)
    profile_template_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_profile_template.id", ondelete="SET NULL"),
        nullable=True,
    )
    cut_length_mm      = Column(Numeric, nullable=False)
    cut_count          = Column(Integer, nullable=False)
    total_weight_kg    = Column(Numeric, nullable=True)
    unit_price         = Column(Numeric, nullable=True)
    price_currency     = Column(String(5), nullable=True, default="TRY")
    fx_rate_to_try     = Column(Numeric(18, 8), nullable=True)
    order_index        = Column(Integer, nullable=True)
    is_cart_active  = Column(Boolean, nullable=False, server_default=expression.true())
    profile_color_id   = Column(PGUUID(as_uuid=True), ForeignKey("color.id"), nullable=True)
    profile_color_text = Column(String(50), nullable=True)

    # --- NEW: Şablondaki boyalı/boyasız kararını proje satırına da taşı ---
    is_painted         = Column(Boolean, nullable=False, default=False)  # NEW ✅

    # --- PDF Flags ---
    cam_ciktisi                   = Column(Boolean, nullable=False, default=True)
    profil_aksesuar_ciktisi       = Column(Boolean, nullable=False, default=True)
    boya_ciktisi                  = Column(Boolean, nullable=False, default=True)
    siparis_ciktisi               = Column(Boolean, nullable=False, default=True)
    optimizasyon_detayli_ciktisi  = Column(Boolean, nullable=False, default=True)
    optimizasyon_detaysiz_ciktisi = Column(Boolean, nullable=False, default=True)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart_system = relationship("CartSystem", back_populates="profiles")
    profile        = relationship("Profile")
    profile_color  = relationship("Color", foreign_keys=[profile_color_id])


class CartSystemGlass(Base):
    __tablename__ = "cart_system_glass"

    id                 = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_system_id  = Column("cart_system_id", PGUUID(as_uuid=True), ForeignKey("cart_system.id", ondelete="CASCADE"), nullable=False)
    glass_type_id      = Column(PGUUID(as_uuid=True), ForeignKey("glass_type.id"), nullable=False)
    glass_template_id  = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_glass_template.id", ondelete="SET NULL"),
        nullable=True,
    )
    width_mm           = Column(Numeric, nullable=False)
    height_mm          = Column(Numeric, nullable=False)
    count              = Column(Integer, nullable=False)
    area_m2            = Column(Numeric, nullable=True)
    order_index        = Column(Integer, nullable=True)
    unit_price        = Column(Numeric, nullable=True)   # 💲 opsiyonel: proje anındaki birim fiyat snapshot
    price_currency    = Column(String(5), nullable=True, default="TRY")
    fx_rate_to_try    = Column(Numeric(18, 8), nullable=True)
    is_cart_active = Column(Boolean, nullable=False, server_default=expression.true())


    # 🔁 Çift cam renk alanları (DB kolon adları birebir korunur)
    glass_color_id_1   = Column(PGUUID(as_uuid=True), ForeignKey("color.id"), nullable=True)
    glass_color_text_1 = Column("glass_color_1", String(50), nullable=True)  # serbest metin kolonu (DB adı: glass_color_1)

    glass_color_id_2   = Column(PGUUID(as_uuid=True), ForeignKey("color.id"), nullable=True)
    glass_color_text_2 = Column("glass_color_2", String(50), nullable=True)  # serbest metin kolonu (DB adı: glass_color_2)

    # 🔗 İlişkiler — isim formatı eskiyle uyumlu (cam rengi ilişkisi)
    glass_color_1      = relationship("Color", foreign_keys=[glass_color_id_1])
    glass_color_2      = relationship("Color", foreign_keys=[glass_color_id_2])

    # --- PDF Flags ---
    cam_ciktisi                   = Column(Boolean, nullable=False, default=True)
    profil_aksesuar_ciktisi       = Column(Boolean, nullable=False, default=True)
    boya_ciktisi                  = Column(Boolean, nullable=False, default=True)
    siparis_ciktisi               = Column(Boolean, nullable=False, default=True)
    optimizasyon_detayli_ciktisi  = Column(Boolean, nullable=False, default=True)
    optimizasyon_detaysiz_ciktisi = Column(Boolean, nullable=False, default=True)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart_system = relationship("CartSystem", back_populates="glasses")
    glass_type     = relationship("GlassType")

    # --- Derived fields from related GlassType (read-only) ---
    @hybrid_property
    def belirtec_1_value(self):
        return self.glass_type.belirtec_1 if self.glass_type else None

    @hybrid_property
    def belirtec_2_value(self):
        return self.glass_type.belirtec_2 if self.glass_type else None



class CartSystemMaterial(Base):
    __tablename__ = "cart_system_material"

    id                 = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_system_id  = Column("cart_system_id", PGUUID(as_uuid=True), ForeignKey("cart_system.id", ondelete="CASCADE"), nullable=False)
    material_id        = Column(PGUUID(as_uuid=True), ForeignKey("other_material.id"), nullable=False)
    material_template_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_material_template.id", ondelete="SET NULL"),
        nullable=True,
    )
    cut_length_mm      = Column(Numeric, nullable=True)
    type               = Column(String(50), nullable=True)
    piece_length_mm    = Column(Integer, nullable=True)
    variant_key        = Column(String(50), nullable=True)
    optimization_result = Column(JSONB, nullable=True)
    count              = Column(Integer, nullable=False)
    unit_price         = Column(Numeric, nullable=True)   # 💲 opsiyonel: proje anındaki birim fiyat snapshot
    price_currency     = Column(String(5), nullable=True, default="TRY")
    fx_rate_to_try     = Column(Numeric(18, 8), nullable=True)
    order_index       = Column(Integer, nullable=True)
    is_cart_active  = Column(Boolean, nullable=False, server_default=expression.true())

    # --- PDF Flags ---
    cam_ciktisi                   = Column(Boolean, nullable=False, default=True)
    profil_aksesuar_ciktisi       = Column(Boolean, nullable=False, default=True)
    boya_ciktisi                  = Column(Boolean, nullable=False, default=True)
    siparis_ciktisi               = Column(Boolean, nullable=False, default=True)
    optimizasyon_detayli_ciktisi  = Column(Boolean, nullable=False, default=True)
    optimizasyon_detaysiz_ciktisi = Column(Boolean, nullable=False, default=True)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart_system = relationship("CartSystem", back_populates="materials")
    material       = relationship("OtherMaterial")

class CartSystemRemote(Base):
    __tablename__ = "cart_system_remote"

    id                = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_system_id = Column("cart_system_id", PGUUID(as_uuid=True), ForeignKey("cart_system.id", ondelete="CASCADE"), nullable=False)
    remote_id         = Column(PGUUID(as_uuid=True), ForeignKey("remote.id"), nullable=False)
    remote_template_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("system_remote_template.id", ondelete="SET NULL"),
        nullable=True,
    )
    count             = Column(Integer, nullable=False)          # kaç adet kumanda
    unit_price        = Column(Numeric, nullable=True)           # opsiyonel: proje anındaki birim fiyatı snapshot
    price_currency    = Column(String(5), nullable=True, default="TRY")
    fx_rate_to_try    = Column(Numeric(18, 8), nullable=True)
    order_index       = Column(Integer, nullable=True)           # şablondaki sırayı korumak için
    is_cart_active = Column(Boolean, nullable=False, server_default=expression.true())

    # --- PDF Flags ---
    cam_ciktisi                   = Column(Boolean, nullable=False, default=True)
    profil_aksesuar_ciktisi       = Column(Boolean, nullable=False, default=True)
    boya_ciktisi                  = Column(Boolean, nullable=False, default=True)
    siparis_ciktisi               = Column(Boolean, nullable=False, default=True)
    optimizasyon_detayli_ciktisi  = Column(Boolean, nullable=False, default=True)
    optimizasyon_detaysiz_ciktisi = Column(Boolean, nullable=False, default=True)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart_system = relationship("CartSystem", back_populates="remotes")
    remote         = relationship("Remote")
