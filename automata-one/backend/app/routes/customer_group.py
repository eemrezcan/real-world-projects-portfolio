from __future__ import annotations

from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import customer_group as customer_group_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.customer import CustomerOut
from app.schemas.customer_group import (
    CustomerGroupCreate,
    CustomerGroupOut,
    CustomerGroupPageOut,
    CustomerGroupUpdate,
)
from app.services.cart_pricing import (
    mark_draft_projects_price_stale_for_customer,
    mark_draft_projects_price_stale_for_customer_group,
)


router = APIRouter(
    prefix="/api/customer-groups",
    tags=["Customer Groups"],
    dependencies=[Depends(get_current_admin)],
)


def _group_or_404(db: Session, group_id: UUID):
    row = customer_group_crud.get_customer_group_by_id(db, group_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Customer group not found")
    return row


@router.get("/", response_model=CustomerGroupPageOut)
def list_customer_groups(
    active_only: bool = Query(default=False),
    search: str | None = Query(default=None, min_length=1),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    items, total = customer_group_crud.get_customer_groups_page(
        db,
        page=page,
        limit=limit,
        active_only=active_only,
        search=search,
    )
    total_pages = ceil(total / limit) if total > 0 else 0
    return CustomerGroupPageOut(
        items=[CustomerGroupOut.from_orm(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.post("/", response_model=CustomerGroupOut, status_code=201)
def create_customer_group(
    payload: CustomerGroupCreate,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        row = customer_group_crud.create_customer_group(db, payload)
        db.commit()
        db.refresh(row)
        row = customer_group_crud.get_customer_group_by_id(db, row.id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Customer group already exists")

    if row is None:
        raise HTTPException(status_code=404, detail="Customer group not found")
    return CustomerGroupOut.from_orm(row)


@router.put("/{group_id}", response_model=CustomerGroupOut)
def update_customer_group(
    group_id: UUID,
    payload: CustomerGroupUpdate,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    group = _group_or_404(db, group_id)
    old_price_list_id = getattr(group, "price_list_id", None)
    try:
        updated = customer_group_crud.update_customer_group(db, group=group, data=payload)
        db.commit()
        db.refresh(updated)
        updated = customer_group_crud.get_customer_group_by_id(db, updated.id)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc))
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Customer group already exists")

    if updated is None:
        raise HTTPException(status_code=404, detail="Customer group not found")
    if getattr(updated, "price_list_id", None) != old_price_list_id:
        mark_draft_projects_price_stale_for_customer_group(
            db,
            customer_group_id=updated.id,
            commit=True,
        )
    return CustomerGroupOut.from_orm(updated)


@router.delete("/{group_id}", status_code=204)
def delete_customer_group(
    group_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    group = _group_or_404(db, group_id)
    customer_group_crud.delete_customer_group(db, group=group)
    db.commit()


@router.put("/{group_id}/customers/{customer_id}", response_model=CustomerOut)
def assign_customer_to_group(
    group_id: UUID,
    customer_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    _group_or_404(db, group_id)
    try:
        customer = customer_group_crud.assign_customer_to_group(
            db,
            customer_id=customer_id,
            group_id=group_id,
        )
        db.commit()
        db.refresh(customer)
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        if "not found" in detail.lower():
            raise HTTPException(status_code=404, detail=detail)
        raise HTTPException(status_code=400, detail=detail)

    mark_draft_projects_price_stale_for_customer(
        db,
        customer_id=customer.id,
        commit=True,
    )
    return CustomerOut.from_orm(customer)
