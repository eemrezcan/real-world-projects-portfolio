from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import get_current_technical_helper_admin
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.calculation_helper import CalculationHelperOut, CalculationHelperUpdate
from app.crud import calculation_helper as crud

router = APIRouter(prefix="/api/me/calculation-helpers", tags=["me-calculation-helpers"])


@router.get("", response_model=CalculationHelperOut)
def get_my_helper(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    # Admin: varsayılan (owner_id=None) kayıt üzerinden döner
    obj = crud.get_by_owner(db, None)
    return crud.serialize_out(obj, is_default=True, has_record=bool(obj))


@router.put("", response_model=CalculationHelperOut)
def upsert_my_helper(
    payload: CalculationHelperUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_technical_helper_admin),
):
    # Admin: varsayılan kaydı (owner_id=None) günceller
    obj = crud.upsert(
        db,
        owner_id=None,
        bicak_payi=payload.bicak_payi,
        boya_payi=payload.boya_payi,
    )
    return crud.serialize_out(obj, is_default=True, has_record=True)
