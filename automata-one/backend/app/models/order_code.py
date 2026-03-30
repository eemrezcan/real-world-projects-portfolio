import uuid

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.sql import func

from app.db.base import Base


class OrderCodeRule(Base):
    __tablename__ = "order_code_rule"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    prefix = Column(String(32), nullable=False, default="SIP")
    separator = Column(String(5), nullable=False, default="-")
    start_number = Column(BigInteger, nullable=False, default=1)
    current_number = Column(BigInteger, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("start_number >= 0", name="ck_order_code_rule_start_nonneg"),
        CheckConstraint("current_number >= 0", name="ck_order_code_rule_current_nonneg"),
        Index("ix_order_code_rule_owner", "owner_id"),
    )


class OrderCodeLedger(Base):
    __tablename__ = "order_code_ledger"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    number = Column(BigInteger, nullable=False)
    used_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("owner_id", "number", name="uq_order_code_ledger_owner_number"),
        Index("ix_order_code_ledger_owner", "owner_id"),
    )
