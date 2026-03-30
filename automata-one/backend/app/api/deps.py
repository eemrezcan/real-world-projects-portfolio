#app/api/deps.py

from collections.abc import Callable

from fastapi import Depends, HTTPException, status
from app.models.app_user import AppUser
from app.core.security import get_current_user, oauth2_scheme


def require_admin_surface(detail: str) -> Callable[..., AppUser]:
    def _require_admin_surface(current_user: AppUser = Depends(get_current_user)) -> AppUser:
        if current_user.role != "admin":
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)
        return current_user

    return _require_admin_surface


def get_current_admin(current_user: AppUser = Depends(get_current_user)):
    if current_user.role != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Sadece admin erişebilir")
    return current_user


def get_current_dealer(current_user: AppUser = Depends(get_current_user)):
    if current_user.role not in ("dealer", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Yetkiniz yok")
    return current_user


def get_current_bulk_admin(current_user: AppUser = Depends(get_current_admin)):
    return current_user


get_current_project_technical_admin = require_admin_surface(
    "Dealer callers cannot access this technical cart surface."
)
get_current_technical_helper_admin = require_admin_surface(
    "Dealer callers cannot access this technical helper surface."
)
