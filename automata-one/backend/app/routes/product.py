from __future__ import annotations

from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import product as product_crud
from app.db.session import get_db
from app.services import cart_pricing_hooks
from app.services.cart_pricing import (
    mark_draft_projects_price_stale_for_product_variant,
)
from app.schemas.product import (
    ProductCreate,
    ProductOut,
    ProductPageOut,
    ProductUpdate,
    ProductVariantCreate,
    ProductVariantOut,
    ProductVariantUpdate,
)


router = APIRouter(
    prefix="/api/products",
    tags=["Products"],
    dependencies=[Depends(get_current_admin)],
)


def _error_to_http(exc: ValueError) -> HTTPException:
    detail = str(exc)
    lowered = detail.lower()
    if "not found" in lowered:
        return HTTPException(status_code=404, detail=detail)
    if "already exists" in lowered:
        return HTTPException(status_code=409, detail=detail)
    return HTTPException(status_code=400, detail=detail)


def _product_or_404(db: Session, product_id: UUID):
    row = product_crud.get_product(db, product_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Product not found")
    return row


@router.get("/", response_model=ProductPageOut)
def list_products(
    search: str | None = Query(default=None, min_length=1),
    source_type: str | None = Query(default=None),
    source_id: UUID | None = Query(default=None),
    source_variant_id: UUID | None = Query(default=None),
    price_mode: str | None = Query(default=None),
    is_active: bool | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
):
    items, total = product_crud.get_products_page(
        db,
        page=page,
        limit=limit,
        search=search,
        source_type=source_type,
        source_id=source_id,
        source_variant_id=source_variant_id,
        price_mode=price_mode,
        is_active=is_active,
    )
    total_pages = ceil(total / limit) if total > 0 else 0
    return ProductPageOut(
        items=[ProductOut.from_orm(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.post("/", response_model=ProductOut, status_code=201)
def create_product(
    payload: ProductCreate,
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.create_product(db, payload)
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")
    return ProductOut.from_orm(row)


@router.get("/{product_id}", response_model=ProductOut)
def get_product(
    product_id: UUID,
    db: Session = Depends(get_db),
):
    row = _product_or_404(db, product_id)
    row = product_crud.hydrate_product_for_output(db, row)
    return ProductOut.from_orm(row)


@router.put("/{product_id}", response_model=ProductOut)
def update_product(
    product_id: UUID,
    payload: ProductUpdate,
    db: Session = Depends(get_db),
):
    _product_or_404(db, product_id)
    try:
        row = product_crud.update_product(db, product_id, payload)
        if row is None:
            raise HTTPException(status_code=404, detail="Product not found")
        db.commit()
        db.refresh(row)
        row = product_crud.hydrate_product_for_output(db, row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product conflict")
    return ProductOut.from_orm(row)


@router.delete("/{product_id}", status_code=204)
def delete_product(
    product_id: UUID,
    db: Session = Depends(get_db),
):
    deleted = product_crud.delete_product(db, product_id)
    if not deleted:
        db.rollback()
        raise HTTPException(status_code=404, detail="Product not found")
    cart_pricing_hooks.mark_project_products_auto_removed_for_deleted_product(
        db,
        product_id=product_id,
        reason_code="SELECTED_LEAF_DELETED",
        commit=False,
    )
    db.commit()
    return


@router.get("/{product_id}/variants", response_model=list[ProductVariantOut])
def list_product_variants(
    product_id: UUID,
    db: Session = Depends(get_db),
):
    rows = product_crud.get_product_variants(db, product_id)
    if rows is None:
        raise HTTPException(status_code=404, detail="Product not found")
    return [ProductVariantOut.from_orm(row) for row in rows]


@router.post("/{product_id}/variants", response_model=ProductVariantOut, status_code=201)
def create_product_variant(
    product_id: UUID,
    payload: ProductVariantCreate,
    db: Session = Depends(get_db),
):
    try:
        row = product_crud.create_product_variant(db, product_id, payload)
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product variant conflict")
    return ProductVariantOut.from_orm(row)


@router.put("/{product_id}/variants/{variant_id}", response_model=ProductVariantOut)
def update_product_variant(
    product_id: UUID,
    variant_id: UUID,
    payload: ProductVariantUpdate,
    db: Session = Depends(get_db),
):
    existing = (
        db.query(product_crud.ProductVariant)
        .filter(
            product_crud.ProductVariant.id == variant_id,
            product_crud.ProductVariant.product_id == product_id,
        )
        .first()
    )
    old_price_override = getattr(existing, "price_override", None) if existing is not None else None
    try:
        row = product_crud.update_product_variant(db, product_id, variant_id, payload)
        if row is None:
            raise HTTPException(status_code=404, detail="Product variant not found")
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Product variant conflict")
    if getattr(row, "price_override", None) != old_price_override:
        mark_draft_projects_price_stale_for_product_variant(
            db,
            product_variant_id=row.id,
            commit=True,
        )
    return ProductVariantOut.from_orm(row)


@router.delete("/{product_id}/variants/{variant_id}", status_code=204)
def delete_product_variant(
    product_id: UUID,
    variant_id: UUID,
    db: Session = Depends(get_db),
):
    deleted = product_crud.delete_product_variant(db, product_id, variant_id)
    if not deleted:
        db.rollback()
        raise HTTPException(status_code=404, detail="Product variant not found")
    cart_pricing_hooks.mark_project_products_auto_removed_for_deleted_product(
        db,
        product_variant_id=variant_id,
        reason_code="SELECTED_LEAF_DELETED",
        commit=False,
    )
    db.commit()
    return
