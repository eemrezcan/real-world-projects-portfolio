from typing import List

from sqlalchemy.orm import Session

from app.models.profile import Profile
from app.schemas.profile_pricing import ProfilePricingLegacyOut, ProfilePricingLegacyOverrideOut


def _to_float(value) -> float:
    if value is None:
        return 0.0
    return float(value)


def get_profile_pricing_legacy(db: Session) -> ProfilePricingLegacyOut:
    priced_profiles = (
        db.query(Profile)
        .filter(
            Profile.is_deleted == False,  # noqa: E712
            (Profile.press_price.isnot(None)) | (Profile.painted_price.isnot(None)),
        )
        .order_by(Profile.profil_kodu.asc())
        .all()
    )

    overrides_out: List[ProfilePricingLegacyOverrideOut] = [
        ProfilePricingLegacyOverrideOut(
            profile_id=profile.id,
            profil_press_fiyat=_to_float(profile.press_price),
            profil_boyali_fiyat=_to_float(profile.painted_price),
            profil_kodu=profile.profil_kodu,
            profil_isim=profile.profil_isim,
        )
        for profile in priced_profiles
    ]

    return ProfilePricingLegacyOut(
        profil_press_fiyat=0.0,
        profil_boyali_fiyat=0.0,
        overrides=overrides_out,
    )
