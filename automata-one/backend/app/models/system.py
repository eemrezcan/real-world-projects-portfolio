# app/models/system.py

import uuid
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    Index,
    Integer,
    String,
    TEXT,
    UniqueConstraint,
    event,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID, TIMESTAMP, JSONB
from sqlalchemy.sql import func, expression
from sqlalchemy.orm import relationship, synonym

from app.db.base import Base


def _canonical_root_identity_for_variant(variant_id: uuid.UUID) -> str:
    return f"sv-root-{variant_id}"


class System(Base):
    __tablename__ = "system"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(100), unique=True, nullable=False)
    description = Column(TEXT, nullable=True)
    photo_url = Column(String(300), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now())
    updated_at = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

    # ✅ publish + soft delete
    is_published = Column(Boolean, nullable=False, server_default=expression.false())
    is_deleted   = Column(Boolean, nullable=False, server_default=expression.false())

    # ✅ aktif/pasif etiketi
    is_active = Column(Boolean, nullable=False, server_default=expression.true())

    # ✅ Liste sırası (küçük -> önce). Varsayılan 0
    sort_index = Column(Integer, nullable=False, server_default="0")

    # Bir system birden fazla varyanta sahiptir
    variants = relationship(
        "SystemVariant",
        back_populates="system",
        cascade="all, delete-orphan",
        order_by=lambda: SystemVariant.sort_index.asc()  # ✅ güvenli
    )


    # DB indeksleri
    __table_args__ = (
        Index("ix_system_sort_index", "sort_index"),
    )


class SystemVariant(Base):
    __tablename__ = "system_variant"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    system_id     = Column(
        UUID(as_uuid=True),
        ForeignKey("system.id", ondelete="CASCADE"),
        nullable=False
    )
    name          = Column(String(100), nullable=False)
    photo_url     = Column(String(300), nullable=True)
    pdf_foto_cikti = Column(String(300), nullable=True)
    created_at    = Column(TIMESTAMP(timezone=True), server_default=func.now())
    updated_at    = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now()
    )

    # ✅ publish + soft delete
    is_published = Column(Boolean, nullable=False, server_default=expression.false())
    is_deleted   = Column(Boolean, nullable=False, server_default=expression.false())

    # ✅ aktif/pasif etiketi
    is_active = Column(Boolean, nullable=False, server_default=expression.true())

    # ✅ Aynı system içindeki liste sırası (küçük -> önce). Varsayılan 0
    sort_index = Column(Integer, nullable=False, server_default="0")
    lineage_root_identity = Column(String(64), nullable=True, index=True)
    lineage_revision = Column(Integer, nullable=False, server_default="1", default=1)
    parent_system_variant_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_variant.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )

    # System ile iki yönlü ilişki
    system = relationship("System", back_populates="variants")
    parent_variant = relationship(
        "SystemVariant",
        remote_side=[id],
        foreign_keys=[parent_system_variant_id],
        backref="child_variants",
    )
    lineage_node = relationship(
        "SystemLineageNode",
        back_populates="legacy_system_variant",
        uselist=False,
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    # Template tablolarıyla ilişkiler
    profile_templates  = relationship(
        "SystemProfileTemplate",
        back_populates="variant",
        cascade="all, delete-orphan",
    )
    glass_templates    = relationship(
        "SystemGlassTemplate",
        back_populates="variant",
        cascade="all, delete-orphan",
    )
    material_templates = relationship(
        "SystemMaterialTemplate",
        back_populates="variant",
        cascade="all, delete-orphan",
    )
    remote_templates = relationship(
        "SystemRemoteTemplate",
        back_populates="variant",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    # Yeni hesap sözleşmesi JSON config
    calc_config = Column(JSONB, nullable=False, server_default="{}")
    # --- UI için: bağlı olduğu System'in adı ---
    @property
    def system_name(self) -> str:
        # FK not null olduğu için normalde her zaman bir System vardır.
        # Yine de None koruması ekliyoruz.
        return self.system.name if self.system is not None else ""
    # DB indeksleri
    __table_args__ = (
        Index("ix_system_variant_system_sort_index", "system_id", "sort_index"),
    )


class SystemLineageNode(Base):
    __tablename__ = "system_lineage_node"
    """Internal lineage storage stays authoritative while public APIs speak `subchild`."""

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    legacy_system_variant_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_variant.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_lineage_node.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    cart_scope_id = Column(UUID(as_uuid=True), nullable=True, index=True)
    display_name = Column(String(120), nullable=True)
    reason_variant_code = Column(String(64), nullable=True)
    source_kind = Column(String(16), nullable=False, server_default="inherited")
    resolution_state = Column(String(16), nullable=False, server_default="active")
    template_lineage_node_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_lineage_node.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    same_source_group_id = Column(String(128), nullable=True, index=True)
    append_only_key = Column(String(256), nullable=True, index=True)
    provenance_path = Column(ARRAY(UUID(as_uuid=True)), nullable=True)
    revision = Column(Integer, nullable=False, server_default="0", default=0)
    depth = Column(Integer, nullable=False, server_default="0", default=0)
    archive_state = Column(String(16), nullable=False, server_default="active", default="active")
    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    lineage_status_reason = Column(String(100), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    legacy_system_variant = relationship("SystemVariant", back_populates="lineage_node")
    parent = relationship(
        "SystemLineageNode",
        remote_side=[id],
        foreign_keys=[parent_id],
        backref="children",
    )
    template_anchor = relationship(
        "SystemLineageNode",
        remote_side=[id],
        foreign_keys=[template_lineage_node_id],
    )
    system_variant_id = synonym("legacy_system_variant_id")
    parent_lineage_node_id = synonym("parent_id")
    lineage_revision = synonym("revision")

    __table_args__ = (
        UniqueConstraint(
            "legacy_system_variant_id",
            name="uq_system_lineage_node_legacy_variant",
        ),
        Index("ix_system_lineage_node_parent_depth", "parent_id", "depth"),
        Index("ix_system_lineage_node_parent_same_source", "parent_id", "same_source_group_id"),
    )


def _lineage_status_from_variant_flags(*, is_active: bool, is_deleted: bool) -> tuple[bool, str | None]:
    if is_deleted:
        return False, "SYSTEM_VARIANT_DELETED"
    if not is_active:
        return False, "SYSTEM_VARIANT_INACTIVE"
    return True, None


# ─────────────────────────────────────────────────────────────────────────────
# Otomatik senkron: Bir System is_active = false yapılırsa, tüm varyantlarını da
# false'a çevir. true yapılırsa varyantları zorla true yapmıyoruz (manuel kalabilir).
# Bu mantık "model seviyesi"nde garanti edilir.
# ─────────────────────────────────────────────────────────────────────────────
@event.listens_for(System, "after_update")
def system_after_update(mapper, connection, target: System):
    # Sadece false'a geçişi zorunlu kapatma sayıyoruz
    if target.is_active is False:
        connection.execute(
            update(SystemVariant)
            .where(SystemVariant.system_id == target.id)
            .values(is_active=False)
        )
        connection.execute(
            update(SystemLineageNode)
            .where(
                SystemLineageNode.legacy_system_variant_id.in_(
                    select(SystemVariant.id).where(SystemVariant.system_id == target.id)
                )
            )
            .values(
                is_active=False,
                lineage_status_reason="SYSTEM_INACTIVE",
            )
        )


@event.listens_for(SystemVariant, "after_insert")
def system_variant_after_insert(mapper, connection, target: SystemVariant):
    connection.execute(
        update(SystemVariant)
        .where(SystemVariant.id == target.id)
        .values(
            lineage_root_identity=(
                target.lineage_root_identity
                if getattr(target, "lineage_root_identity", None)
                else _canonical_root_identity_for_variant(target.id)
            ),
            lineage_revision=max(int(getattr(target, "lineage_revision", 1) or 1), 1),
        )
    )
    lineage_is_active, lineage_reason = _lineage_status_from_variant_flags(
        is_active=bool(target.is_active),
        is_deleted=bool(target.is_deleted),
    )
    existing = connection.execute(
        select(SystemLineageNode.id).where(
            SystemLineageNode.legacy_system_variant_id == target.id
        )
    ).first()
    if existing is None:
        connection.execute(
            insert(SystemLineageNode).values(
                id=uuid.uuid4(),
                legacy_system_variant_id=target.id,
                parent_id=None,
                depth=0,
                is_active=lineage_is_active,
                lineage_status_reason=lineage_reason,
            )
        )


@event.listens_for(SystemVariant, "after_update")
def system_variant_after_update(mapper, connection, target: SystemVariant):
    connection.execute(
        update(SystemVariant)
        .where(SystemVariant.id == target.id)
        .values(
            lineage_root_identity=(
                target.lineage_root_identity
                if getattr(target, "lineage_root_identity", None)
                else _canonical_root_identity_for_variant(target.id)
            ),
            lineage_revision=max(int(getattr(target, "lineage_revision", 1) or 1), 1),
        )
    )
    lineage_is_active, lineage_reason = _lineage_status_from_variant_flags(
        is_active=bool(target.is_active),
        is_deleted=bool(target.is_deleted),
    )
    connection.execute(
        update(SystemLineageNode)
        .where(SystemLineageNode.legacy_system_variant_id == target.id)
        .values(
            is_active=lineage_is_active,
            lineage_status_reason=lineage_reason,
        )
    )
