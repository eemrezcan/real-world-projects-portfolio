from __future__ import annotations

from math import ceil

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.profile import Profile
from app.schemas.pricing import DealerMyPricesOut, DealerProfilePriceOut
from app.services.pricing import get_effective_price_list, get_effective_profile_price_pair


router = APIRouter(prefix="/api/pricing", tags=["Pricing"])


@router.get("/my-prices", response_model=DealerMyPricesOut)
def get_dealer_prices(
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    search: str | None = Query(default=None, min_length=1),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    if current_user.role != "dealer":
        raise HTTPException(status_code=403, detail="Bu endpoint sadece bayiler icindir")

    query = db.query(Profile).filter(
        Profile.is_deleted == False,  # noqa: E712
        Profile.is_active == True,  # noqa: E712
    )
    if search:
        like = f"%{search.strip().lower()}%"
        query = query.filter(
            or_(
                func.lower(Profile.profil_kodu).like(like),
                func.lower(Profile.profil_isim).like(like),
            )
        )

    total = query.order_by(None).count()
    rows = (
        query.order_by(Profile.profil_isim.asc(), Profile.profil_kodu.asc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    effective_price_list = get_effective_price_list(
        db,
        customer_id=None,
        dealer_id=current_user.id,
    )

    items: list[DealerProfilePriceOut] = []
    for row in rows:
        press_price, painted_price, price_source = get_effective_profile_price_pair(
            db,
            profile=row,
            customer_id=None,
            dealer_id=current_user.id,
            price_list=effective_price_list,
            fallback_zero=True,
        )
        items.append(
            DealerProfilePriceOut(
                profile_id=row.id,
                profil_kodu=row.profil_kodu,
                profil_isim=row.profil_isim,
                press_price=float(press_price or 0),
                painted_price=float(painted_price or 0),
                price_source=price_source,
            )
        )

    total_pages = ceil(total / limit) if total > 0 else 0
    return DealerMyPricesOut(
        items=items,
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
        effective_price_list_id=getattr(effective_price_list, "id", None),
        effective_price_list_name=getattr(effective_price_list, "name", None),
    )
