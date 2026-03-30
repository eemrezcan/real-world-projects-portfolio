from __future__ import annotations

from math import ceil
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.currency_rate import CurrencyRate
from app.schemas.currency_rate import CurrencyRateUpsertIn


def _normalize_currency(code: str) -> str:
    normalized = str(code or "").strip().upper()
    if len(normalized) < 3 or len(normalized) > 5 or not normalized.isalpha():
        raise ValueError("Invalid currency code")
    return normalized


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


def list_currency_rates_page(
    db: Session,
    *,
    page: int = 1,
    limit: int = 50,
    base_currency: str | None = None,
    quote_currency: str | None = None,
    active_only: bool = False,
) -> tuple[list[CurrencyRate], int]:
    query = db.query(CurrencyRate)
    if base_currency:
        query = query.filter(CurrencyRate.base_currency == _normalize_currency(base_currency))
    if quote_currency:
        query = query.filter(CurrencyRate.quote_currency == _normalize_currency(quote_currency))
    if active_only:
        query = query.filter(CurrencyRate.is_active == True)  # noqa: E712

    total = query.order_by(None).count()
    rows = (
        query.order_by(
            CurrencyRate.base_currency.asc(),
            CurrencyRate.quote_currency.asc(),
            CurrencyRate.updated_at.desc(),
        )
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return rows, total


def upsert_currency_rate(db: Session, *, data: CurrencyRateUpsertIn) -> CurrencyRate:
    base_currency = _normalize_currency(data.base_currency)
    quote_currency = _normalize_currency(data.quote_currency)
    row = (
        db.query(CurrencyRate)
        .filter(
            CurrencyRate.base_currency == base_currency,
            CurrencyRate.quote_currency == quote_currency,
        )
        .first()
    )
    if row is None:
        row = CurrencyRate(
            base_currency=base_currency,
            quote_currency=quote_currency,
        )

    row.rate = data.rate
    row.source = str(data.source or "manual").strip() or "manual"
    row.is_active = bool(data.is_active)
    if data.fetched_at is not None:
        row.fetched_at = data.fetched_at

    db.add(row)
    db.flush()
    from app.services import pricing as pricing_service

    pricing_service.invalidate_exchange_rate_cache(
        base_currency=base_currency,
        quote_currency=quote_currency,
    )
    return row


def delete_currency_rate(db: Session, *, rate_id: UUID) -> None:
    row = db.query(CurrencyRate).filter(CurrencyRate.id == rate_id).first()
    if row is None:
        raise ValueError("Currency rate not found")
    base_currency = row.base_currency
    quote_currency = row.quote_currency
    db.delete(row)
    db.flush()
    from app.services import pricing as pricing_service

    pricing_service.invalidate_exchange_rate_cache(
        base_currency=base_currency,
        quote_currency=quote_currency,
    )
