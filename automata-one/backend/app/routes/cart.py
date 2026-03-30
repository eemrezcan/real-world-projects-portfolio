from __future__ import annotations

from datetime import datetime, timezone
from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.order import Order
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_product import CartProduct
from app.schemas.cart import (
    CartApproveOut,
    CartCreateIn,
    CartOut,
    CartPageOut,
    CartProductCreateIn,
    CartProductListOut,
    CartProductOut,
    CartProductUpdateIn,
    CartSystemCreateIn,
    CartSystemOut,
    CartSystemRowsOut,
    CartSystemUpdateIn,
    CartUpdateIn,
)


router = APIRouter(prefix="/api/carts", tags=["Carts"])


def _can_read_cart(current_user: AppUser, cart: Cart) -> bool:
    if current_user.role == "admin":
        return True
    return cart.created_by == current_user.id


def _ensure_cart_or_404(db: Session, cart_id: UUID, current_user: AppUser) -> Cart:
    row = db.query(Cart).filter(Cart.id == cart_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Cart not found")
    if not _can_read_cart(current_user, row):
        raise HTTPException(status_code=404, detail="Cart not found")
    return row


def _next_cart_code(db: Session, owner_id: UUID) -> str:
    count = db.query(Cart).filter(Cart.created_by == owner_id).count()
    return f"CART-{count + 1:05d}"


def _to_cart_out(row: Cart) -> CartOut:
    return CartOut(
        id=row.id,
        cart_code=str(row.cart_code),
        cart_name=str(row.cart_name),
        customer_id=row.customer_id,
        folder_id=row.folder_id,
        created_by=row.created_by,
        cart_status=str(getattr(row, "cart_status", "open")),
        approval_date=row.approval_date,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _build_rows_out(system: CartSystem) -> CartSystemRowsOut:
    return CartSystemRowsOut(
        profiles=[
            {
                "id": row.id,
                "cart_system_id": system.id,
                "profile_id": row.profile_id,
                "cut_length_mm": row.cut_length_mm,
                "cut_count": row.cut_count,
                "total_weight_kg": row.total_weight_kg,
            }
            for row in system.profiles
        ],
        glasses=[
            {
                "id": row.id,
                "cart_system_id": system.id,
                "glass_type_id": row.glass_type_id,
                "width_mm": row.width_mm,
                "height_mm": row.height_mm,
                "count": row.count,
                "area_m2": row.area_m2,
            }
            for row in system.glasses
        ],
        materials=[
            {
                "id": row.id,
                "cart_system_id": system.id,
                "material_id": row.material_id,
                "variant_key": row.variant_key,
                "cut_length_mm": row.cut_length_mm,
                "count": row.count,
            }
            for row in system.materials
        ],
        remotes=[
            {
                "id": row.id,
                "cart_system_id": system.id,
                "remote_id": row.remote_id,
                "count": row.count,
            }
            for row in system.remotes
        ],
    )


def _to_system_out(system: CartSystem) -> CartSystemOut:
    return CartSystemOut(
        id=system.id,
        cart_id=system.cart_id,
        subchild_id=system.subchild_id or system.id,
        sort_index=int(getattr(system, "sort_index", 0) or 0),
        created_at=system.created_at,
        updated_at=system.updated_at,
        rows=_build_rows_out(system),
    )


def _replace_system_rows(db: Session, system: CartSystem, payload_rows) -> None:
    db.query(CartSystemProfile).filter(CartSystemProfile.cart_system_id == system.id).delete()
    db.query(CartSystemGlass).filter(CartSystemGlass.cart_system_id == system.id).delete()
    db.query(CartSystemMaterial).filter(CartSystemMaterial.cart_system_id == system.id).delete()
    db.query(CartSystemRemote).filter(CartSystemRemote.cart_system_id == system.id).delete()

    for row in payload_rows.profiles:
        db.add(
            CartSystemProfile(
                cart_system_id=system.id,
                profile_id=row.profile_id,
                cut_length_mm=row.cut_length_mm,
                cut_count=row.cut_count,
                total_weight_kg=row.total_weight_kg,
            )
        )
    for row in payload_rows.glasses:
        db.add(
            CartSystemGlass(
                cart_system_id=system.id,
                glass_type_id=row.glass_type_id,
                width_mm=row.width_mm,
                height_mm=row.height_mm,
                count=row.count,
                area_m2=row.area_m2,
            )
        )
    for row in payload_rows.materials:
        db.add(
            CartSystemMaterial(
                cart_system_id=system.id,
                material_id=row.material_id,
                variant_key=row.variant_key,
                cut_length_mm=row.cut_length_mm,
                count=row.count,
            )
        )
    for row in payload_rows.remotes:
        db.add(
            CartSystemRemote(
                cart_system_id=system.id,
                remote_id=row.remote_id,
                count=row.count,
            )
        )


@router.post("/", response_model=CartOut, status_code=201)
def create_cart(
    payload: CartCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    now = datetime.now(timezone.utc)
    row = Cart(
        cart_code=_next_cart_code(db, current_user.id),
        cart_name=payload.cart_name,
        customer_id=payload.customer_id,
        folder_id=payload.folder_id,
        created_by=current_user.id,
        cart_status="open",
        approval_date=None,
        created_at=now,
        updated_at=now,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _to_cart_out(row)


@router.get("/", response_model=CartPageOut)
def list_carts(
    status: str | None = Query(default=None, pattern="^(open|approved|cancelled)$"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    query = db.query(Cart)
    if current_user.role != "admin":
        query = query.filter(Cart.created_by == current_user.id)
    if status:
        query = query.filter(Cart.cart_status == status)

    total = query.count()
    offset = (page - 1) * limit
    items = query.order_by(Cart.updated_at.desc()).offset(offset).limit(limit).all()
    total_pages = ceil(total / limit) if total > 0 else 0
    return CartPageOut(
        items=[_to_cart_out(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/{cart_id}", response_model=CartOut)
def get_cart(
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = _ensure_cart_or_404(db, cart_id, current_user)
    return _to_cart_out(row)


@router.put("/{cart_id}", response_model=CartOut)
def update_cart(
    cart_id: UUID,
    payload: CartUpdateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = _ensure_cart_or_404(db, cart_id, current_user)
    if payload.cart_name is not None:
        row.cart_name = payload.cart_name
    if payload.customer_id is not None:
        row.customer_id = payload.customer_id
    if payload.folder_id is not None:
        row.folder_id = payload.folder_id
    if payload.cart_status is not None:
        row.cart_status = payload.cart_status
    db.add(row)
    db.commit()
    db.refresh(row)
    return _to_cart_out(row)


@router.delete("/{cart_id}", status_code=204, response_class=Response)
def delete_cart(
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = _ensure_cart_or_404(db, cart_id, current_user)
    db.delete(row)
    db.commit()
    return Response(status_code=204)


@router.post("/{cart_id}/approve", response_model=CartApproveOut)
def approve_cart(
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = _ensure_cart_or_404(db, cart_id, current_user)
    if row.cart_status == "cancelled":
        raise HTTPException(status_code=409, detail="Cancelled cart cannot be approved")
    existing = db.query(Order).filter(Order.cart_id == row.id).first()
    if existing is None:
        existing = Order(
            order_code=f"ORD-{str(row.id)[:8]}",
            cart_id=row.id,
            tenant_id=row.created_by,
            customer_id=row.customer_id,
            status="approved",
            created_by=current_user.id,
        )
        db.add(existing)
    row.cart_status = "approved"
    if row.approval_date is None:
        row.approval_date = datetime.now(timezone.utc)
    db.add(row)
    db.commit()
    db.refresh(existing)
    db.refresh(row)
    return CartApproveOut(
        order_id=existing.id,
        order_code=existing.order_code,
        cart_id=row.id,
        approved_at=row.approval_date,
    )


@router.get("/{cart_id}/systems", response_model=list[CartSystemOut])
def list_cart_systems(
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    rows = (
        db.query(CartSystem)
        .filter(CartSystem.cart_id == cart_id)
        .order_by(CartSystem.sort_index.asc(), CartSystem.created_at.asc())
        .all()
    )
    return [_to_system_out(row) for row in rows]


@router.post("/{cart_id}/systems", response_model=CartSystemOut, status_code=201)
def add_cart_system(
    cart_id: UUID,
    payload: CartSystemCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = CartSystem(
        cart_id=cart_id,
        subchild_id=payload.subchild_id,
        sort_index=int(payload.sort_index or 0),
    )
    db.add(row)
    db.flush()
    _replace_system_rows(db, row, payload.rows)
    db.commit()
    db.refresh(row)
    return _to_system_out(row)


@router.get("/{cart_id}/systems/{cart_system_id}", response_model=CartSystemOut)
def get_cart_system(
    cart_id: UUID,
    cart_system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = (
        db.query(CartSystem)
        .filter(CartSystem.id == cart_system_id, CartSystem.cart_id == cart_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Cart system not found")
    return _to_system_out(row)


@router.put("/{cart_id}/systems/{cart_system_id}", response_model=CartSystemOut)
def update_cart_system(
    cart_id: UUID,
    cart_system_id: UUID,
    payload: CartSystemUpdateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = (
        db.query(CartSystem)
        .filter(CartSystem.id == cart_system_id, CartSystem.cart_id == cart_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Cart system not found")
    if payload.sort_index is not None:
        row.sort_index = int(payload.sort_index)
    if payload.rows is not None:
        _replace_system_rows(db, row, payload.rows)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _to_system_out(row)


@router.delete("/{cart_id}/systems/{cart_system_id}", status_code=204, response_class=Response)
def delete_cart_system(
    cart_id: UUID,
    cart_system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = (
        db.query(CartSystem)
        .filter(CartSystem.id == cart_system_id, CartSystem.cart_id == cart_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Cart system not found")
    db.delete(row)
    db.commit()
    return Response(status_code=204)


def _to_cart_product_out(row: CartProduct) -> CartProductOut:
    return CartProductOut(
        id=row.id,
        cart_id=row.cart_id,
        product_id=row.product_id,
        product_variant_id=row.product_variant_id,
        quantity=row.quantity,
        is_active=bool(row.is_active),
        order_index=int(row.order_index or 0),
        note=row.note,
        metadata=row.component_metadata,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.get("/{cart_id}/products", response_model=CartProductListOut)
def list_cart_products(
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    rows = (
        db.query(CartProduct)
        .filter(CartProduct.cart_id == cart_id)
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )
    return CartProductListOut(items=[_to_cart_product_out(row) for row in rows])


@router.post("/{cart_id}/products", response_model=CartProductOut, status_code=201)
def add_cart_product(
    cart_id: UUID,
    payload: CartProductCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = CartProduct(
        cart_id=cart_id,
        product_id=payload.product_id,
        product_variant_id=payload.product_variant_id,
        quantity=payload.quantity,
        unit_price=0,
        price_currency="TRY",
        fx_rate_to_try=1,
        note=payload.note,
        component_metadata=payload.metadata,
        order_index=int(payload.order_index or 0),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return _to_cart_product_out(row)


@router.put("/{cart_id}/products/{cart_product_id}", response_model=CartProductOut)
def update_cart_product(
    cart_id: UUID,
    cart_product_id: UUID,
    payload: CartProductUpdateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = (
        db.query(CartProduct)
        .filter(CartProduct.id == cart_product_id, CartProduct.cart_id == cart_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Cart product not found")
    if payload.product_variant_id is not None:
        row.product_variant_id = payload.product_variant_id
    if payload.quantity is not None:
        row.quantity = payload.quantity
    if payload.note is not None:
        row.note = payload.note
    if payload.metadata is not None:
        row.component_metadata = payload.metadata
    if payload.order_index is not None:
        row.order_index = int(payload.order_index)
    if payload.is_active is not None:
        row.is_active = bool(payload.is_active)
    db.add(row)
    db.commit()
    db.refresh(row)
    return _to_cart_product_out(row)


@router.delete("/{cart_id}/products/{cart_product_id}", status_code=204, response_class=Response)
def delete_cart_product(
    cart_id: UUID,
    cart_product_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ensure_cart_or_404(db, cart_id, current_user)
    row = (
        db.query(CartProduct)
        .filter(CartProduct.id == cart_product_id, CartProduct.cart_id == cart_id)
        .first()
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Cart product not found")
    db.delete(row)
    db.commit()
    return Response(status_code=204)
