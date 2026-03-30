from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_technical_helper_admin
from app.crud.bulk_optimization import (
    apply_bulk_optimization_to_stock,
    create_bulk_optimization,
    get_bulk_optimization,
    list_bulk_optimizations,
    serialize_bulk_optimization,
)
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.bulk_optimization import (
    BulkApplyStockOut,
    BulkOptimizationListOut,
    BulkOptimizationOut,
    BulkOptimizationSaveIn,
)

router = APIRouter(prefix="/api/bulk-optimization", tags=["Bulk Optimization"])


@router.post("/", response_model=BulkOptimizationOut, status_code=201)
def create_bulk_optimization_endpoint(
    payload: BulkOptimizationSaveIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    try:
        row = create_bulk_optimization(db, actor=current_user, payload=payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return BulkOptimizationOut(**serialize_bulk_optimization(row))


@router.get("/{bulk_id}", response_model=BulkOptimizationOut)
def get_bulk_optimization_endpoint(
    bulk_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    row = get_bulk_optimization(db, bulk_id=bulk_id, actor=current_user)
    if row is None:
        raise HTTPException(status_code=404, detail="Bulk optimization not found")
    return BulkOptimizationOut(**serialize_bulk_optimization(row))


@router.get("/", response_model=BulkOptimizationListOut)
def list_bulk_optimization_endpoint(
    folder_id: Optional[UUID] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    items = list_bulk_optimizations(db, actor=current_user, folder_id=folder_id)
    return BulkOptimizationListOut(
        items=[BulkOptimizationOut(**serialize_bulk_optimization(item)) for item in items],
        total=len(items),
    )


@router.post("/{bulk_id}/apply-stock", response_model=BulkApplyStockOut)
def apply_bulk_optimization_to_stock_endpoint(
    bulk_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    try:
        out = apply_bulk_optimization_to_stock(db, bulk_id=bulk_id, actor=current_user)
    except ValueError as exc:
        message = str(exc)
        if message == "Bulk optimization not found":
            raise HTTPException(status_code=404, detail=message)
        if message == "Bulk optimization already applied to stock":
            raise HTTPException(status_code=409, detail=message)
        raise HTTPException(status_code=400, detail=message)
    return BulkApplyStockOut(**out)
