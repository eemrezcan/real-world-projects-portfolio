from __future__ import annotations

from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import customer_group as customer_group_crud
from app.crud import price_list as price_list_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.price_list import PriceListItem
from app.schemas.customer_group import CustomerGroupOut
from app.schemas.price_list import (
    AssignDealerPriceListIn,
    AssignGroupPriceListIn,
    PriceListCreate,
    PriceListDetailOut,
    PriceListItemBulkIn,
    PriceListItemOut,
    PriceListItemUpsertIn,
    PriceListOut,
    PriceListPageOut,
    PriceListRepriceIn,
    PriceListRepriceOut,
    PriceListUpdate,
)
from app.schemas.user import DealerOut
from app.services.cart_pricing import (
    mark_all_draft_projects_price_stale,
    mark_draft_projects_price_stale_for_customer_group,
    mark_draft_projects_price_stale_for_dealer,
    mark_draft_projects_price_stale_for_price_list,
    mark_projects_price_fresh_by_ids,
)


router = APIRouter(
    prefix="/api/price-lists",
    tags=["Price Lists"],
    dependencies=[Depends(get_current_admin)],
)


def _error_to_http(exc: ValueError) -> HTTPException:
    detail = str(exc)
    lowered = detail.lower()
    if "not found" in lowered:
        return HTTPException(status_code=404, detail=detail)
    if "cannot be deleted" in lowered:
        return HTTPException(status_code=409, detail=detail)
    return HTTPException(status_code=400, detail=detail)


def _price_list_or_404(db: Session, price_list_id: UUID):
    row = price_list_crud.get_price_list_by_id(db, price_list_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Price list not found")
    return row


@router.get("/", response_model=PriceListPageOut)
def list_price_lists(
    active_only: bool = Query(default=False),
    search: str | None = Query(default=None, min_length=1),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    items, total = price_list_crud.get_price_lists_page(
        db,
        page=page,
        limit=limit,
        active_only=active_only,
        search=search,
    )
    total_pages = ceil(total / limit) if total > 0 else 0
    return PriceListPageOut(
        items=[PriceListOut.from_orm(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.post("/", response_model=PriceListOut, status_code=201)
def create_price_list(
    payload: PriceListCreate,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        row = price_list_crud.create_price_list(db, payload)
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Price list conflict")
    if bool(getattr(row, "is_default", False)):
        mark_all_draft_projects_price_stale(db, commit=True)
    return PriceListOut.from_orm(row)


@router.put("/assign/dealer/{dealer_id}", response_model=DealerOut)
def assign_price_list_to_dealer(
    dealer_id: UUID,
    payload: AssignDealerPriceListIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        dealer = price_list_crud.assign_price_list_to_dealer(
            db,
            dealer_id=dealer_id,
            price_list_id=payload.price_list_id,
        )
        db.commit()
        db.refresh(dealer)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    mark_draft_projects_price_stale_for_dealer(db, dealer_id=dealer.id, commit=True)
    return DealerOut.from_orm(dealer)


@router.put("/assign/customer-group/{group_id}", response_model=CustomerGroupOut)
def assign_price_list_to_customer_group(
    group_id: UUID,
    payload: AssignGroupPriceListIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        group = price_list_crud.assign_price_list_to_customer_group(
            db,
            group_id=group_id,
            price_list_id=payload.price_list_id,
        )
        db.commit()
        db.refresh(group)
        group = customer_group_crud.get_customer_group_by_id(db, group.id)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    if group is None:
        raise HTTPException(status_code=404, detail="Customer group not found")
    mark_draft_projects_price_stale_for_customer_group(
        db,
        customer_group_id=group.id,
        commit=True,
    )
    return CustomerGroupOut.from_orm(group)


@router.post("/reprice/assignment", response_model=PriceListRepriceOut)
def run_assignment_reprice(
    payload: PriceListRepriceIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        result = price_list_crud.run_assignment_reprice(
            db,
            dealer_id=payload.dealer_id,
            customer_group_id=payload.customer_group_id,
            apply_changes=payload.apply_changes,
            actor_id=_.id,
        )
        if payload.apply_changes:
            db.commit()
        else:
            db.rollback()
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    if payload.apply_changes:
        mark_projects_price_fresh_by_ids(
            db,
            cart_ids=list(result.get("affected_cart_ids") or []),
            commit=True,
        )
    return PriceListRepriceOut(**result)


@router.get("/{price_list_id}", response_model=PriceListDetailOut)
def get_price_list_detail(
    price_list_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    row = _price_list_or_404(db, price_list_id)
    try:
        items = price_list_crud.get_price_list_items(db, price_list_id=price_list_id)
    except ValueError as exc:
        raise _error_to_http(exc)
    return PriceListDetailOut(
        id=row.id,
        name=row.name,
        description=row.description,
        currency=row.currency,
        price_type=row.price_type,
        default_multiplier=row.default_multiplier,
        is_active=row.is_active,
        is_default=row.is_default,
        items=[PriceListItemOut.from_orm(item) for item in items],
        item_count=len(items),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.put("/{price_list_id}", response_model=PriceListOut)
def update_price_list(
    price_list_id: UUID,
    payload: PriceListUpdate,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    row = _price_list_or_404(db, price_list_id)
    old_values = {
        "currency": row.currency,
        "price_type": row.price_type,
        "default_multiplier": row.default_multiplier,
        "is_active": row.is_active,
        "is_default": row.is_default,
    }
    try:
        updated = price_list_crud.update_price_list(db, row=row, data=payload)
        db.commit()
        db.refresh(updated)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Price list conflict")
    new_values = {
        "currency": updated.currency,
        "price_type": updated.price_type,
        "default_multiplier": updated.default_multiplier,
        "is_active": updated.is_active,
        "is_default": updated.is_default,
    }
    if any(old_values[key] != new_values[key] for key in ("is_active", "is_default")):
        mark_all_draft_projects_price_stale(db, commit=True)
    elif any(old_values[key] != new_values[key] for key in ("currency", "price_type", "default_multiplier")):
        mark_draft_projects_price_stale_for_price_list(
            db,
            price_list_id=updated.id,
            commit=True,
        )
    return PriceListOut.from_orm(updated)


@router.delete("/{price_list_id}", status_code=204)
def delete_price_list(
    price_list_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    row = _price_list_or_404(db, price_list_id)
    try:
        price_list_crud.delete_price_list(db, row=row)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    mark_all_draft_projects_price_stale(db, commit=True)


@router.get("/{price_list_id}/items", response_model=list[PriceListItemOut])
def list_price_list_items(
    price_list_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    _price_list_or_404(db, price_list_id)
    try:
        items = price_list_crud.get_price_list_items(db, price_list_id=price_list_id)
    except ValueError as exc:
        raise _error_to_http(exc)
    return [PriceListItemOut.from_orm(item) for item in items]


@router.post("/{price_list_id}/items", response_model=PriceListItemOut)
def upsert_price_list_item(
    price_list_id: UUID,
    payload: PriceListItemUpsertIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    price_list = _price_list_or_404(db, price_list_id)
    try:
        row = price_list_crud.upsert_price_list_item(
            db,
            price_list=price_list,
            data=payload,
        )
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Price list item conflict")
    mark_draft_projects_price_stale_for_price_list(
        db,
        price_list_id=price_list.id,
        commit=True,
    )
    return PriceListItemOut.from_orm(row)


@router.post("/{price_list_id}/items/bulk", response_model=list[PriceListItemOut])
def bulk_upsert_price_list_items(
    price_list_id: UUID,
    payload: PriceListItemBulkIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    price_list = _price_list_or_404(db, price_list_id)
    try:
        rows = price_list_crud.bulk_upsert_price_list_items(
            db,
            price_list=price_list,
            items=payload.items,
        )
        db.commit()
        for row in rows:
            db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Price list item conflict")
    mark_draft_projects_price_stale_for_price_list(
        db,
        price_list_id=price_list.id,
        commit=True,
    )
    return [PriceListItemOut.from_orm(row) for row in rows]


@router.delete("/{price_list_id}/items/{item_id}", status_code=204)
def delete_price_list_item(
    price_list_id: UUID,
    item_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    _price_list_or_404(db, price_list_id)
    row = (
        db.query(PriceListItem)
        .filter(
            PriceListItem.id == item_id,
            PriceListItem.price_list_id == price_list_id,
        )
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Price list item not found")
    try:
        price_list_crud.delete_price_list_item(
            db,
            price_list_id=price_list_id,
            row_id=item_id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    mark_draft_projects_price_stale_for_price_list(
        db,
        price_list_id=price_list_id,
        commit=True,
    )
