from typing import List
from uuid import UUID

from pydantic import BaseModel, Field


class ProfilePricingLegacyOverrideOut(BaseModel):
    profile_id: UUID
    profil_press_fiyat: float
    profil_boyali_fiyat: float
    profil_kodu: str
    profil_isim: str


class ProfilePricingLegacyOut(BaseModel):
    profil_press_fiyat: float = Field(..., description="Deprecated legacy field. Always 0 in Faz 2.")
    profil_boyali_fiyat: float = Field(..., description="Deprecated legacy field. Always 0 in Faz 2.")
    overrides: List[ProfilePricingLegacyOverrideOut] = Field(default_factory=list)
