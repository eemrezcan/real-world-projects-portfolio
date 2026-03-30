import uuid

from sqlalchemy import Column, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderVersion(Base):
    __tablename__ = "order_version"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    version_number = Column(Integer, nullable=False)
    snapshot_version_id = Column(String(128), nullable=True)

    snapshot_data = Column(JSONB, nullable=False)
    items_snapshot = Column(JSONB, nullable=False)
    pricing_snapshot = Column(JSONB, nullable=True)
    # New writes store a versioned object; historical rows may still contain the legacy list payload.
    lineage_manifest = Column(
        JSONB,
        nullable=False,
        server_default=text(
            "jsonb_build_object('manifest_version', 2, 'system_rows', jsonb_build_array())"
        ),
    )

    reason = Column(Text, nullable=True)
    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    order = relationship("Order", back_populates="versions")

    __table_args__ = (
        UniqueConstraint("order_id", "version_number", name="uq_order_version"),
        Index("ix_order_version_order", "order_id"),
        Index("ix_order_version_snapshot_version_id", "snapshot_version_id"),
        Index("ix_order_version_created_at", "created_at"),
    )
