# app/utils/ownership.py
from fastapi import HTTPException, status


def is_owned_by_user(obj, current_user_id, owner_field: str) -> bool:
    if not obj:
        return False
    if getattr(obj, "is_deleted", False):
        return False
    return getattr(obj, owner_field, None) == current_user_id


def ensure_owner_or_404(obj, current_user_id, owner_field: str):
    if not obj:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Kayıt bulunamadı")
    # varsa soft-delete’i kontrol et (Customer’da var, Cart’te yok)
    if getattr(obj, "is_deleted", False):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Kayıt bulunamadı")
    owner_id = getattr(obj, owner_field)
    if owner_id != current_user_id:
        # başka tenant’ın kaydını ifşa etmemek için 404
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Kayıt bulunamadı")
    return obj
