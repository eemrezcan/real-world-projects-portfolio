from __future__ import annotations

import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID, TIMESTAMP
from sqlalchemy.orm import synonym
from sqlalchemy.sql import expression, func

from app.db.base import Base


class InventoryItem(Base):
    __tablename__ = "inventory_item"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    item_type = Column(String(30), nullable=False)
    item_id = Column(UUID(as_uuid=True), nullable=False)
    variant_key = Column(String(50), nullable=True)

    # Balance is always stored in base_uom.
    base_uom = Column(String(10), nullable=False)
    factor_to_base = Column(Numeric, nullable=False, server_default="1")
    current_qty_base = Column(Numeric, nullable=False, server_default="0")
    min_qty_base = Column(Numeric, nullable=False, server_default="0")

    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        # PostgreSQL treats NULLs as distinct in unique constraints.
        # Use partial unique indexes so NULL variant_key rows are also unique per (item_type, item_id).
        Index(
            "uq_inventory_item_type_item_variant_not_null",
            "item_type",
            "item_id",
            "variant_key",
            unique=True,
            postgresql_where=text("variant_key IS NOT NULL"),
        ),
        Index(
            "uq_inventory_item_type_item_null_variant",
            "item_type",
            "item_id",
            unique=True,
            postgresql_where=text("variant_key IS NULL"),
        ),
        CheckConstraint("item_type IN ('profile','glass','other_material','remote','product')", name="ck_inventory_item_type"),
        CheckConstraint("base_uom IN ('KG','M','ADET','M2')", name="ck_inventory_item_base_uom"),
        CheckConstraint("factor_to_base > 0", name="ck_inventory_item_factor_to_base_positive"),
        Index("ix_inventory_item_type", "item_type"),
        Index("ix_inventory_item_item_id", "item_id"),
    )


class CartInventoryTx(Base):
    __tablename__ = "cart_inventory_tx"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    cart_id = Column(UUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)

    status = Column(String(20), nullable=False)
    mode = Column(String(30), nullable=False)

    batch_id = Column(UUID(as_uuid=True), nullable=True)
    summary_json = Column(JSONB, nullable=True)
    error_code = Column(String(100), nullable=True)
    error_detail = Column(Text, nullable=True)

    created_by = Column(UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "cart_id", name="uq_cart_inventory_tx_tenant_cart"),
        CheckConstraint("status IN ('PENDING','POSTED','FAILED')", name="ck_project_inventory_tx_status"),
        CheckConstraint(
            "mode IN ('cancel','allow_negative','skip_deduction')",
            name="ck_project_inventory_tx_mode",
        ),
        Index("ix_project_inventory_tx_tenant_status", "tenant_id", "status"),
    )


class InventoryMovement(Base):
    __tablename__ = "inventory_movement"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    inventory_item_id = Column(UUID(as_uuid=True), ForeignKey("inventory_item.id", ondelete="CASCADE"), nullable=False)

    movement_type = Column(String(20), nullable=False)
    reason = Column(String(40), nullable=False)
    source_type = Column(String(40), nullable=True)

    qty_delta_base = Column(Numeric, nullable=False)
    balance_before_base = Column(Numeric, nullable=False)
    balance_after_base = Column(Numeric, nullable=False)

    batch_id = Column(UUID(as_uuid=True), nullable=True)
    cart_id = Column(UUID(as_uuid=True), ForeignKey("cart.id", ondelete="SET NULL"), nullable=True)
    idempotency_key = Column(String(120), nullable=True)
    note = Column(Text, nullable=True)

    created_by = Column(UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_inventory_movement_tenant_idempotency"),
        CheckConstraint(
            "movement_type IN ('IN','OUT','ADJUST','RESERVE','RELEASE')",
            name="ck_inventory_movement_type",
        ),
        CheckConstraint(
            "source_type IS NULL OR source_type IN "
            "('system_optimization','direct_product_sale','manual_adjust','stock_return','initial_load')",
            name="ck_inventory_movement_source_type",
        ),
        Index("ix_inventory_movement_tenant_created_at", "tenant_id", "created_at"),
        Index("ix_inventory_movement_item_created_at", "inventory_item_id", "created_at"),
    )


class InventoryAuditSnapshot(Base):
    __tablename__ = "inventory_audit_snapshot"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(UUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    batch_id = Column(UUID(as_uuid=True), nullable=True)
    source_scope = Column(String(40), nullable=False)
    expected_rows = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    applied_rows = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    discrepancy_rows = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    created_by = Column(UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_inventory_audit_snapshot_cart_created", "cart_id", "created_at"),
        Index("ix_inventory_audit_snapshot_batch", "batch_id"),
        Index("ix_inventory_audit_snapshot_source_scope", "source_scope"),
    )
