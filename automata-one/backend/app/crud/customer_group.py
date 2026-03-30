from __future__ import annotations

from math import ceil
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models.customer import Customer
from app.models.customer_group import CustomerGroup
from app.models.price_list import PriceList
from app.schemas.customer_group import CustomerGroupCreate, CustomerGroupUpdate


def build_page_meta(*, total: int, page: int, limit: int) -> dict:
    total_pages = ceil(total / limit) if total > 0 else 0
    return {
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "has_next": (page < total_pages) if total_pages > 0 else False,
        "has_prev": (page > 1) and (total_pages > 0),
    }


def _attach_group_meta(db: Session, groups: list[CustomerGroup]) -> None:
    if not groups:
        return

    group_ids = [row.id for row in groups]
    counts = {
        group_id: count
        for group_id, count in (
            db.query(
                Customer.customer_group_id,
                func.count(Customer.id),
            )
            .filter(
                Customer.is_deleted == False,  # noqa: E712
                Customer.customer_group_id.in_(group_ids),
            )
            .group_by(Customer.customer_group_id)
            .all()
        )
    }

    for group in groups:
        setattr(group, "customer_count", int(counts.get(group.id, 0)))
        setattr(group, "price_list_name", getattr(group.price_list, "name", None))


def get_customer_groups_page(
    db: Session,
    *,
    page: int = 1,
    limit: int = 50,
    active_only: bool = False,
    search: str | None = None,
) -> tuple[list[CustomerGroup], int]:
    query = db.query(CustomerGroup).outerjoin(PriceList, PriceList.id == CustomerGroup.price_list_id)
    if active_only:
        query = query.filter(CustomerGroup.is_active == True)  # noqa: E712
    if search:
        like = f"%{search.strip().lower()}%"
        query = query.filter(func.lower(CustomerGroup.name).like(like))

    total = query.order_by(None).count()
    items = (
        query.order_by(CustomerGroup.sort_order.asc(), CustomerGroup.name.asc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    _attach_group_meta(db, items)
    return items, total


def get_customer_group_by_id(db: Session, group_id: UUID) -> CustomerGroup | None:
    row = (
        db.query(CustomerGroup)
        .outerjoin(PriceList, PriceList.id == CustomerGroup.price_list_id)
        .filter(CustomerGroup.id == group_id)
        .first()
    )
    if row is not None:
        _attach_group_meta(db, [row])
    return row


def create_customer_group(db: Session, data: CustomerGroupCreate) -> CustomerGroup:
    if data.price_list_id is not None:
        exists = db.query(PriceList.id).filter(PriceList.id == data.price_list_id).first()
        if exists is None:
            raise ValueError("Price list not found")

    row = CustomerGroup(
        name=data.name.strip(),
        description=data.description,
        sort_order=int(data.sort_order),
        is_active=bool(data.is_active),
        price_list_id=data.price_list_id,
    )
    db.add(row)
    db.flush()
    _attach_group_meta(db, [row])
    return row


def update_customer_group(
    db: Session,
    *,
    group: CustomerGroup,
    data: CustomerGroupUpdate,
) -> CustomerGroup:
    payload = data.dict(exclude_unset=True)

    if "price_list_id" in payload and payload["price_list_id"] is not None:
        exists = db.query(PriceList.id).filter(PriceList.id == payload["price_list_id"]).first()
        if exists is None:
            raise ValueError("Price list not found")

    if "name" in payload and payload["name"] is not None:
        group.name = payload["name"].strip()
    if "description" in payload:
        group.description = payload["description"]
    if "sort_order" in payload and payload["sort_order"] is not None:
        group.sort_order = int(payload["sort_order"])
    if "is_active" in payload and payload["is_active"] is not None:
        group.is_active = bool(payload["is_active"])
    if "price_list_id" in payload:
        group.price_list_id = payload["price_list_id"]

    db.add(group)
    db.flush()
    _attach_group_meta(db, [group])
    return group


def delete_customer_group(db: Session, *, group: CustomerGroup) -> None:
    db.delete(group)
    db.flush()


def assign_customer_to_group(
    db: Session,
    *,
    customer_id: UUID,
    group_id: UUID,
) -> Customer:
    customer = (
        db.query(Customer)
        .filter(
            Customer.id == customer_id,
            Customer.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if customer is None:
        raise ValueError("Customer not found")

    group = (
        db.query(CustomerGroup)
        .filter(
            CustomerGroup.id == group_id,
            CustomerGroup.is_active == True,  # noqa: E712
        )
        .first()
    )
    if group is None:
        raise ValueError("Customer group not found")

    customer.customer_group_id = group.id
    db.add(customer)
    db.flush()
    return customer
