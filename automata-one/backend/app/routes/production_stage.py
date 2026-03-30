from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import production_stage as production_stage_crud
from app.db.session import get_db
from app.schemas.production_stage import (
    ProductionStageCreate,
    ProductionStageOut,
    ProductionStageReorderIn,
    ProductionStageUpdate,
)

router = APIRouter(
    prefix="/api/production-stages",
    tags=["Production Stages"],
    dependencies=[Depends(get_current_admin)],
)


@router.get("/", response_model=list[ProductionStageOut])
def list_production_stages(
    active_only: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    rows = production_stage_crud.get_production_stages(db, active_only=active_only)
    return [ProductionStageOut.from_orm(row) for row in rows]


@router.post("/", response_model=ProductionStageOut, status_code=201)
def create_production_stage(
    payload: ProductionStageCreate,
    db: Session = Depends(get_db),
):
    row = production_stage_crud.create_production_stage(db, payload)
    db.commit()
    db.refresh(row)
    return ProductionStageOut.from_orm(row)


@router.put("/reorder", response_model=list[ProductionStageOut])
def reorder_production_stages(
    payload: ProductionStageReorderIn,
    db: Session = Depends(get_db),
):
    try:
        rows = production_stage_crud.reorder_production_stages(db, payload.stage_ids)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    return [ProductionStageOut.from_orm(row) for row in rows]


@router.put("/{stage_id}", response_model=ProductionStageOut)
def update_production_stage(
    stage_id: UUID,
    payload: ProductionStageUpdate,
    db: Session = Depends(get_db),
):
    try:
        row = production_stage_crud.update_production_stage(db, stage_id, payload)
    except ValueError as exc:
        detail = str(exc)
        status_code = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)
    db.commit()
    db.refresh(row)
    return ProductionStageOut.from_orm(row)


@router.delete("/{stage_id}", status_code=204)
def delete_production_stage(
    stage_id: UUID,
    db: Session = Depends(get_db),
):
    try:
        production_stage_crud.delete_production_stage(db, stage_id)
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        if "default" in lower or "used" in lower:
            raise HTTPException(status_code=409, detail=detail)
        raise HTTPException(status_code=400, detail=detail)
    db.commit()
    return None
