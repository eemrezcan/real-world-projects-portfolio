from __future__ import annotations

from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel


class DealerProfilePriceOut(BaseModel):
    profile_id: UUID
    profil_kodu: str
    profil_isim: str
    press_price: float
    painted_price: float
    price_source: Literal["price_list", "profile", "fallback"]


class DealerMyPricesOut(BaseModel):
    items: list[DealerProfilePriceOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
    effective_price_list_id: Optional[UUID] = None
    effective_price_list_name: Optional[str] = None
