from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.crud import currency_rate as currency_rate_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.currency_rate import CurrencyRateOut, CurrencyRatePageOut, CurrencyRateUpsertIn


router = APIRouter(
    prefix="/api/currency-rates",
    tags=["Currency Rates"],
    dependencies=[Depends(get_current_admin)],
)


def _error_to_http(exc: ValueError) -> HTTPException:
    detail = str(exc)
    if "not found" in detail.lower():
        return HTTPException(status_code=404, detail=detail)
    return HTTPException(status_code=400, detail=detail)


@router.get("/", response_model=CurrencyRatePageOut)
def list_currency_rates(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    base_currency: str | None = Query(default=None, min_length=3, max_length=5),
    quote_currency: str | None = Query(default=None, min_length=3, max_length=5),
    active_only: bool = Query(default=False),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        rows, total = currency_rate_crud.list_currency_rates_page(
            db,
            page=page,
            limit=limit,
            base_currency=base_currency,
            quote_currency=quote_currency,
            active_only=active_only,
        )
    except ValueError as exc:
        raise _error_to_http(exc)
    meta = currency_rate_crud.build_page_meta(total=total, page=page, limit=limit)
    return CurrencyRatePageOut(
        items=[CurrencyRateOut.from_orm(row) for row in rows],
        **meta,
    )


@router.post("/", response_model=CurrencyRateOut)
def upsert_currency_rate(
    payload: CurrencyRateUpsertIn,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        row = currency_rate_crud.upsert_currency_rate(db, data=payload)
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Currency rate conflict")
    return CurrencyRateOut.from_orm(row)


@router.delete("/{rate_id}", status_code=204)
def delete_currency_rate(
    rate_id: UUID,
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    try:
        currency_rate_crud.delete_currency_rate(db, rate_id=rate_id)
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise _error_to_http(exc)
