# app/schemas/pdf.py
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID
from datetime import datetime

from pydantic import AnyHttpUrl, BaseModel, Field

# -------- Titles --------
class PdfTitleTemplateBase(BaseModel):
    key: str = Field(..., min_length=1, max_length=100)
    config_json: Dict[str, Any]

class PdfTitleTemplateCreate(PdfTitleTemplateBase):
    pass

class PdfTitleTemplateUpdate(BaseModel):
    key: Optional[str] = Field(None, min_length=1, max_length=100)
    config_json: Optional[Dict[str, Any]]

class PdfTitleTemplateOut(PdfTitleTemplateBase):
    id: UUID
    created_at: datetime
    updated_at: datetime
    class Config:
        orm_mode = True


# -------- Brands --------
class PdfBrandBase(BaseModel):
    key: str = Field(..., min_length=1, max_length=100)
    config_json: Dict[str, Any]

class PdfBrandCreate(PdfBrandBase):
    pass

class PdfBrandUpdate(BaseModel):
    key: Optional[str] = Field(None, min_length=1, max_length=100)
    config_json: Optional[Dict[str, Any]]

class PdfBrandOut(PdfBrandBase):
    id: UUID
    logo_url: Optional[Union[AnyHttpUrl, str]] = None
    created_at: datetime
    updated_at: datetime
    class Config:
        orm_mode = True

# -------- Brand Logo --------
class PdfBrandLogoOut(BaseModel):
    brand_id: UUID
    logo_url: Optional[Union[AnyHttpUrl, str]] = None


class PdfContentSummaryOut(BaseModel):
    has_systems: bool = False
    has_products: bool = False
    has_extras: bool = False


class PdfCartInfoOut(BaseModel):
    cart_id: UUID
    cart_code: str
    cart_name: str
    created_at: Optional[datetime] = None
    is_teklif: bool = True
    pricing_mode: Literal["press", "painted", "default"] = "default"
    pricing_source: Literal["snapshot", "generated"] = "generated"


class PdfCustomerInfoOut(BaseModel):
    customer_id: Optional[UUID] = None
    name: Optional[str] = None
    company_name: Optional[str] = None


class PdfLineItemOut(BaseModel):
    item_type: str
    item_id: Optional[UUID] = None
    item_name: Optional[str] = None
    variant_label: Optional[str] = None
    qty: Decimal = Decimal("0")
    qty_uom: Optional[str] = None
    unit_price: Decimal = Decimal("0")
    total_price: Decimal = Decimal("0")
    price_currency: str = "TRY"
    note: Optional[str] = None


class PdfTotalsOut(BaseModel):
    systems_total: Decimal = Decimal("0")
    products_total: Decimal = Decimal("0")
    extras_total: Decimal = Decimal("0")
    subtotal: Decimal = Decimal("0")
    tax_rate: Decimal = Decimal("0")
    tax_amount: Decimal = Decimal("0")
    grand_total: Decimal = Decimal("0")
    currency: str = "TRY"


class CartOrderPdfPayloadOut(BaseModel):
    cart: PdfCartInfoOut
    customer: PdfCustomerInfoOut
    content_summary: PdfContentSummaryOut = Field(default_factory=PdfContentSummaryOut)
    warnings: List[str] = Field(default_factory=list)
    systems: List[PdfLineItemOut] = Field(default_factory=list)
    products: List[PdfLineItemOut] = Field(default_factory=list)
    extras: List[PdfLineItemOut] = Field(default_factory=list)
    totals: PdfTotalsOut = Field(default_factory=PdfTotalsOut)


class CartProductListPdfPayloadOut(BaseModel):
    cart: PdfCartInfoOut
    customer: PdfCustomerInfoOut
    content_summary: PdfContentSummaryOut = Field(default_factory=PdfContentSummaryOut)
    warnings: List[str] = Field(default_factory=list)
    products: List[PdfLineItemOut] = Field(default_factory=list)
    totals: PdfTotalsOut = Field(default_factory=PdfTotalsOut)
