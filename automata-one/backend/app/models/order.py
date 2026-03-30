import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship, synonym
from sqlalchemy.sql import func

from app.db.base import Base


class Order(Base):
    __tablename__ = "order"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_code = Column(String(50), nullable=False)

    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False, unique=True)
    tenant_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    customer_id = Column(PGUUID(as_uuid=True), ForeignKey("customer.id", ondelete="SET NULL"), nullable=True)

    status = Column(String(30), nullable=False, default="approved")
    priority = Column(String(20), nullable=False, default="normal")

    due_date = Column(TIMESTAMP(timezone=True), nullable=True)
    approval_date = Column(TIMESTAMP(timezone=True), nullable=True)
    cancellation_date = Column(TIMESTAMP(timezone=True), nullable=True)
    cancellation_reason = Column(Text, nullable=True)
    planned_production_start = Column(TIMESTAMP(timezone=True), nullable=True)
    planned_production_end = Column(TIMESTAMP(timezone=True), nullable=True)
    actual_production_start = Column(TIMESTAMP(timezone=True), nullable=True)
    actual_production_end = Column(TIMESTAMP(timezone=True), nullable=True)
    production_progress = Column(Numeric(5, 2), nullable=False, default=0, server_default="0")

    pricing_snapshot_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("order_pricing_snapshot.id", ondelete="SET NULL"),
        nullable=True,
    )

    subtotal = Column(Numeric(12, 2), nullable=False, default=0)
    discount_total = Column(Numeric(12, 2), nullable=False, default=0)
    tax_rate = Column(Numeric(5, 4), nullable=False, default=0.20)
    tax_amount = Column(Numeric(12, 2), nullable=False, default=0)
    grand_total = Column(Numeric(12, 2), nullable=False, default=0)
    payment_status = Column(String(20), nullable=False, default="unpaid")
    total_paid = Column(Numeric(12, 2), nullable=False, default=0)
    remaining_balance = Column(Numeric(12, 2), nullable=False, default=0)
    payment_due_date = Column(TIMESTAMP(timezone=True), nullable=True)

    notes = Column(Text, nullable=True)
    current_version = Column(Integer, nullable=False, default=1)

    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart = relationship(
        "Cart",
        back_populates="order",
        uselist=False,
        foreign_keys=[cart_id],
        passive_deletes=True,
    )
    tenant = relationship("AppUser", foreign_keys=[tenant_id])
    customer = relationship("Customer", foreign_keys=[customer_id])
    pricing_snapshot = relationship("OrderPricingSnapshot", foreign_keys=[pricing_snapshot_id])
    history = relationship("OrderHistory", back_populates="order", cascade="all, delete-orphan", passive_deletes=True)
    versions = relationship("OrderVersion", back_populates="order", cascade="all, delete-orphan", passive_deletes=True)
    change_orders = relationship(
        "ChangeOrder",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    production_stages = relationship(
        "OrderProductionStage",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    delivery = relationship(
        "OrderDelivery",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
        uselist=False,
    )
    discounts = relationship(
        "OrderDiscount",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    payments = relationship(
        "OrderPayment",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )
    order_notes = relationship(
        "OrderNote",
        back_populates="order",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        UniqueConstraint("cart_id", name="uq_order_cart"),
        UniqueConstraint("tenant_id", "order_code", name="uq_order_code_tenant"),
        CheckConstraint(
            "status IN ('new','approved','confirmed','in_production','produced','ready_for_delivery','in_delivery','delivered','cancelled')",
            name="ck_order_status",
        ),
        CheckConstraint("priority IN ('normal','urgent','critical')", name="ck_order_priority"),
        CheckConstraint("payment_status IN ('unpaid','partial','paid','overdue')", name="ck_order_payment_status"),
        Index("ix_order_status", "status"),
        Index("ix_order_tenant", "tenant_id"),
        Index("ix_order_priority", "priority"),
        Index("ix_order_due_date", "due_date"),
        Index("ix_order_customer", "customer_id"),
        Index("ix_order_production_progress", "production_progress"),
    )
