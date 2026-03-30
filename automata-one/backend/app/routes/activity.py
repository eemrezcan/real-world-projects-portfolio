from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.crud import order as order_crud
from app.crud.cart import get_project
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.activity import ActivityCreateIn, ActivityItemOut, ActivityPageOut
from app.services.activity import create_activity, get_project_note_feed
from app.utils.ownership import ensure_owner_or_404


router = APIRouter(prefix="/api/activities", tags=["Activities"])


def _ensure_project_access(cart, current_user: AppUser):
    if cart is None:
        raise HTTPException(status_code=404, detail="Cart not found")
    if current_user.role == "admin":
        return cart
    ensure_owner_or_404(cart, current_user.id, "created_by")
    return cart


def _ensure_order_access(db: Session, entity_id: UUID, current_user: AppUser):
    order = order_crud.get_order_by_id(db, entity_id)
    try:
        return order_crud.ensure_order_access(order, current_user=current_user)
    except ValueError:
        raise HTTPException(status_code=404, detail="Order not found")


@router.post("", response_model=ActivityItemOut, status_code=201)
def add_activity(
    payload: ActivityCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    if payload.kind != "user_note":
        raise HTTPException(status_code=400, detail="Only user_note can be created manually")

    if payload.entity_type == "order":
        _ensure_order_access(db, payload.entity_id, current_user)
    elif payload.entity_type == "cart":
        cart = get_project(db, payload.entity_id)
        _ensure_project_access(cart, current_user)
    else:
        raise HTTPException(status_code=400, detail="Unsupported entity_type")

    row = create_activity(
        db,
        payload=payload,
        created_by=current_user.id,
    )
    db.commit()
    setattr(row, "creator_name", current_user.name)
    setattr(row, "creator_role", current_user.role)
    return ActivityItemOut.from_orm(row)


@router.get("/{cart_id}", response_model=ActivityPageOut)
def list_project_activities(
    cart_id: UUID,
    visibility: str | None = Query(default=None, pattern="^(internal|customer)$"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    cart = get_project(db, cart_id)
    _ensure_project_access(cart, current_user)

    effective_visibility = visibility
    if current_user.role != "admin":
        if visibility == "internal":
            raise HTTPException(status_code=403, detail="Internal visibility is not allowed")
        effective_visibility = "customer"

    order = order_crud.get_order_by_cart_id(db, cart_id)
    items, total = get_project_note_feed(
        db,
        cart_id=cart_id,
        order_id=getattr(order, "id", None),
        visibility=effective_visibility,
        page=page,
        limit=limit,
    )
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return ActivityPageOut(
        items=[ActivityItemOut.from_orm(item) for item in items],
        **meta,
    )
