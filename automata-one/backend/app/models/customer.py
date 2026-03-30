import uuid
from sqlalchemy import Boolean, Column, ForeignKey, Index, String, func as sa_func
from sqlalchemy.dialects.postgresql import UUID as PGUUID, TIMESTAMP
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship

from app.db.base import Base


class Customer(Base):
    __tablename__ = "customer"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    dealer_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False
    )
    company_name = Column(String(100), nullable=False)   # Firma ismi
    name = Column(String(100), nullable=False)           # Müşteri ismi
    phone = Column(String(20), nullable=True)
    city = Column(String(100), nullable=True)
    address = Column(String(255), nullable=True)
    customer_group_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("customer_group.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_deleted = Column(Boolean, nullable=False, default=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now())

    # İlişkiler
    customer_user = relationship("AppUser", back_populates="customers")
    customer_group = relationship("CustomerGroup", back_populates="customers")

    @property
    def customer_group_name(self):
        return self.customer_group.name if self.customer_group is not None else None


# 🔹 Sık filtre için birleşik index
Index("ix_customer_owner_notdeleted", Customer.dealer_id, Customer.is_deleted)
Index("ix_customer_group_id", Customer.customer_group_id)

# 🔸 OPSİYONEL: Aynı bayide aynı müşteri ismini (aktif kayıtlarda) tekilleştir
#    Postgres kısmi unique index: is_deleted = false iken (dealer_id, lower(name)) benzersiz.
#    İstemezsen bu bloğu silebilirsin.
Index(
    "ux_customer_owner_name_active",
    sa_func.lower(Customer.name),
    Customer.dealer_id,
    unique=True,
    postgresql_where=(Customer.is_deleted == False)
)
