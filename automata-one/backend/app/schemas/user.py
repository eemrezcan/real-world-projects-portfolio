# app/schemas/user.py

from pydantic import BaseModel, EmailStr, Field,  root_validator
from uuid import UUID
from datetime import datetime
from typing import Optional, Literal, List

class UserOut(BaseModel):
    id: UUID
    username: str
    role: str
    created_at: datetime

    class Config:
        orm_mode = True

# ---- Dealer (Bayi) şemaları ----
class DealerInviteCreate(BaseModel):
    name: str = Field(..., min_length=1)
    email: EmailStr
    phone: Optional[str] = None
    owner_name: Optional[str] = None
    city: Optional[str] = None

class DealerUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1)
    email: Optional[EmailStr] = None
    phone: Optional[str] = None
    owner_name: Optional[str] = None
    city: Optional[str] = None
    status: Optional[Literal["active", "invited", "suspended"]] = None

class DealerOut(BaseModel):
    id: UUID
    username: Optional[str]
    role: Literal["dealer", "admin"] = "dealer"
    name: Optional[str]
    email: Optional[EmailStr]
    phone: Optional[str]
    owner_name: Optional[str]
    city: Optional[str]
    price_list_id: Optional[UUID] = None
    status: Literal["invited", "active", "suspended"]
    is_deleted: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True  # (Pydantic v1) — v2 kullanıyorsan: from_attributes = True

class DealerPageOut(BaseModel):
    items: List[DealerOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool

# ---- Admin: bayi kullanıcı adı-şifre atama ----
class DealerAdminSetupIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)
    send_email: bool = False

class DealerAdminSetupOut(BaseModel):
    dealer_id: UUID
    email_sent: bool
    username: Optional[str] = None
    password: Optional[str] = None
# ---- Auth akış şemaları ----
class AcceptInviteIn(BaseModel):
    token: str = Field(..., min_length=32)                 # maildeki token
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=8)

class ForgotPasswordIn(BaseModel):
    email: EmailStr

class ResetPasswordIn(BaseModel):
    token: str = Field(..., min_length=32)
    password: str = Field(..., min_length=8)

class ChangePasswordIn(BaseModel):
    old_password: str = Field(..., min_length=8)
    new_password: str = Field(..., min_length=8)


class DealerReactivateIn(BaseModel):
    id: Optional[UUID] = None
    email: Optional[EmailStr] = None

    @root_validator(pre=True)
    def _one_of_id_or_email(cls, values):
        if not values.get("id") and not values.get("email"):
            raise ValueError("id veya email alanlarından en az biri zorunludur.")
        return values


class ChangeUsernameIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)

class ChangeUsernameOut(BaseModel):
    username: str
