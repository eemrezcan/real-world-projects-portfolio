from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.db.session import get_db
from app.models.app_user import AppUser
from app.crud import profile_pricing as crud
from app.schemas.profile_pricing import ProfilePricingLegacyOut


router = APIRouter(prefix="/api/profile-pricing", tags=["Profile Pricing"])


@router.get("", response_model=ProfilePricingLegacyOut)
def get_profile_pricing_endpoint(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _ = current_user
    return crud.get_profile_pricing_legacy(db)


@router.put("", dependencies=[Depends(get_current_admin)])
def put_profile_pricing_endpoint(
    db: Session = Depends(get_db),
):
    _ = db
    raise HTTPException(
        status_code=410,
        detail="Deprecated. Use /api/catalog/profiles/{id} or /api/catalog/profiles/bulk-pricing",
    )
