# app/crud/pdf.py
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import List, Optional
from uuid import UUID
from sqlalchemy.orm import Session
from sqlalchemy import or_

from app.crud.cart import get_project_pdf_readiness
from app.crud.order_pricing_snapshot import build_generated_pricing_snapshot_payload, get_latest_pricing_snapshot
from app.models.customer import Customer
from app.models.pdf import PdfTitleTemplate, PdfBrand
from app.models.cart import Cart
from app.models.cart_product import CartProduct


PDF_TAX_RATE = Decimal("0.20")
PDF_MONEY_PLACES = Decimal("0.01")

# ------------------ DEFAULT TITLES ------------------
# ------------------ DEFAULT TITLES ------------------
DEFAULT_TITLES: List[dict] = [
    {
        "key": "pdf.optimize.detayli0",
        "config_json": {
            "theme": "default",
            "title": "Optimizasyon (Detaylı)",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "İlgili",      "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "requirements.contact_person"},
                {"label": "Renk",        "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.profile_color.name"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
    {
        "key": "pdf.optimize.detaysiz0",
        "config_json": {
            "theme": "default",
            "title": "Optimizasyon (Detaysız)",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "İlgili",      "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "requirements.contact_person"},
                {"label": "Renk",        "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.profile_color.name"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
    {
        "key": "pdf.profileAccessory0",
        "config_json": {
            "theme": "default",
            "title": "Profil Aksesuar Listesi",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "İlgili",      "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "requirements.contact_person"},
                {"label": "Renk",        "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.profile_color.name"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
    {
        "key": "pdf.paint0",
        "config_json": {
            "theme": "default",
            "title": "Boya Çıktısı",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "İlgili",      "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "requirements.contact_person"},
                {"label": "Renk",        "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.profile_color.name"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
    {
        "key": "pdf.glass0",
        "config_json": {
            "theme": "default",
            "title": "Cam Çıktısı",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": True, "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True, "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True, "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True, "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
    {
        "key": "pdf.order0",
        "config_json": {
            "theme": "default",
            "title": "Sipariş Çıktısı",
            "infoRows": [
                {"label": "Proje Adı",   "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "projectName"},
                {"label": "Müşteri",     "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.customer.name"},
                {"label": "Tarih",       "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueExpr":  "date(proje.created_at)"},
                {"label": "İlgili",      "hAlign": "left", "vAlign": "middle", "enabled": False, "labelMode": "inline", "valueField": "requirements.contact_person"},
                {"label": "Renk",        "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "requirements.profile_color.name"},
                {"label": "Proforma No", "hAlign": "left", "vAlign": "middle", "enabled": True,  "labelMode": "inline", "valueField": "proje.cart_code"},
            ],
            "schemaVersion": 1,
            "headerBrandKey": "brand.default",
            "infoRowsLayout": {"cellPaddingX": 6, "cellPaddingY": 6, "columnsPerRow": 3},
        },
    },
]

# -------- Titles (CRUD) --------
def titles_list(db: Session, owner_id: UUID, q: Optional[str] = None) -> List[PdfTitleTemplate]:
    qry = db.query(PdfTitleTemplate).filter(PdfTitleTemplate.owner_id == owner_id)
    if q:
        like = f"%{q}%"
        # (tek alan ama or_ ile bırakıyorum, ileride genişlerse kolay)
        qry = qry.filter(or_(PdfTitleTemplate.key.ilike(like)))
    return qry.order_by(PdfTitleTemplate.created_at.desc()).all()

def title_get(db: Session, owner_id: UUID, id: UUID) -> Optional[PdfTitleTemplate]:
    return db.query(PdfTitleTemplate).filter(
        PdfTitleTemplate.id == id,
        PdfTitleTemplate.owner_id == owner_id
    ).first()

def title_get_by_key(db: Session, owner_id: UUID, key: str) -> Optional[PdfTitleTemplate]:
    return db.query(PdfTitleTemplate).filter(
        PdfTitleTemplate.key == key,
        PdfTitleTemplate.owner_id == owner_id
    ).first()

def title_create(db: Session, owner_id: UUID, key: str, config_json: dict) -> PdfTitleTemplate:
    obj = PdfTitleTemplate(owner_id=owner_id, key=key, config_json=config_json)
    db.add(obj); db.commit(); db.refresh(obj)
    return obj

def title_update(db: Session, obj: PdfTitleTemplate, *, key: Optional[str]=None, config_json: Optional[dict]=None) -> PdfTitleTemplate:
    if key is not None: obj.key = key
    if config_json is not None: obj.config_json = config_json
    db.add(obj); db.commit(); db.refresh(obj)
    return obj

def title_delete(db: Session, obj: PdfTitleTemplate) -> None:
    db.delete(obj); db.commit()

def titles_ensure_defaults_verbose(db: Session, owner_id: UUID) -> list[str]:
    """
    Eksik default title'ları ekler ve eklenen key'leri döner.
    Eklenecek bir şey yoksa boş liste döner.
    """
    existing = {t.key for t in titles_list(db, owner_id)}
    created_keys: list[str] = []
    for tpl in DEFAULT_TITLES:
        if tpl["key"] not in existing:
            db.add(PdfTitleTemplate(owner_id=owner_id, key=tpl["key"], config_json=tpl["config_json"]))
            created_keys.append(tpl["key"])
    if created_keys:
        db.commit()
    return created_keys


def titles_ensure_defaults(db: Session, owner_id: UUID) -> None:
    """
    Geriye uyumlu kısa sürüm: sadece verbose fonksiyonunu çağırır.
    Dönen listeyi kullanmaz; behavior aynı kalır.
    """
    _ = titles_ensure_defaults_verbose(db, owner_id)
    return None


# ---------- Brands (tekil) ----------

DEFAULT_BRAND_KEY = "brand.default"
DEFAULT_BRAND_CONFIG = {
    "layout": "splitBrand",
    "rightBox": {
        "lines": [
            {"type": "labelValue", "label": "Adres",     "value": "Adres"},
            {"type": "labelValue", "label": "Tel",       "value": "Telefon Numarası"},
            {"type": "labelValue", "label": "WebSitesi", "value": "Web Sitesi"},
            {"type": "labelValue", "label": "mail",      "value": "mail"}
        ],
        "title": "Bayi İsmi"
    },
    "leftImage": {"type": "PNG", "width": 260, "height": 90}
}

def brand_get_single(db: Session, owner_id: UUID) -> Optional[PdfBrand]:
    return db.query(PdfBrand).filter(PdfBrand.owner_id == owner_id).first()

def brand_ensure_default(db: Session, owner_id: UUID) -> PdfBrand:
    obj = brand_get_single(db, owner_id)
    if obj:
        return obj
    obj = PdfBrand(owner_id=owner_id, key=DEFAULT_BRAND_KEY, config_json=DEFAULT_BRAND_CONFIG)
    db.add(obj); db.commit(); db.refresh(obj)
    return obj

def brand_update(db: Session, obj: PdfBrand, *, key: Optional[str]=None, config_json: Optional[dict]=None) -> PdfBrand:
    if key is not None: obj.key = key
    if config_json is not None: obj.config_json = config_json
    db.add(obj); db.commit(); db.refresh(obj)
    return obj

def brand_delete(db: Session, obj: PdfBrand) -> None:
    db.delete(obj); db.commit()

def brand_set_logo(db: Session, obj: PdfBrand, logo_url: str) -> PdfBrand:
    obj.logo_url = logo_url
    db.add(obj); db.commit(); db.refresh(obj)
    return obj

def brand_clear_logo(db: Session, obj: PdfBrand) -> PdfBrand:
    obj.logo_url = None
    db.add(obj); db.commit(); db.refresh(obj)
    return obj


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _money(value: Decimal) -> Decimal:
    return value.quantize(PDF_MONEY_PLACES, rounding=ROUND_HALF_UP)


def _get_project_with_customer(
    db: Session,
    *,
    cart_id: UUID,
) -> tuple[Cart, Optional[Customer]]:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")

    customer = None
    customer_id = getattr(cart, "customer_id", None)
    if customer_id is not None:
        customer = db.query(Customer).filter(Customer.id == customer_id).first()
    return cart, customer


def _project_info_payload(
    *,
    cart: Cart,
    pricing_mode: str,
    pricing_source: str,
) -> dict:
    return {
        "cart_id": cart.id,
        "cart_code": getattr(cart, "cart_code", ""),
        "cart_name": getattr(cart, "cart_name", ""),
        "created_at": getattr(cart, "created_at", None),
        "is_teklif": bool(getattr(cart, "is_teklif", True)),
        "pricing_mode": pricing_mode,
        "pricing_source": pricing_source,
        "pricing_snapshot_created_at": getattr(cart, "pricing_snapshot_created_at", None),
        "pricing_is_stale": bool(getattr(cart, "pricing_is_stale", False)),
        "pricing_stale_since": getattr(cart, "pricing_stale_since", None),
    }


def _customer_info_payload(customer: Optional[Customer], *, customer_id: UUID | None) -> dict:
    return {
        "customer_id": customer_id,
        "name": getattr(customer, "name", None),
        "company_name": getattr(customer, "company_name", None),
    }


def _totals_payload(
    totals: dict,
    *,
    products_total_override: Decimal | None = None,
    subtotal_override: Decimal | None = None,
    tax_rate_override: Decimal | None = None,
    tax_amount_override: Decimal | None = None,
    grand_total_override: Decimal | None = None,
    currency: str = "TRY",
) -> dict:
    systems_total = _money(_to_decimal(totals.get("systems_total")))
    products_total = _money(
        products_total_override
        if products_total_override is not None
        else _to_decimal(totals.get("products_total"))
    )
    extras_total = _money(_to_decimal(totals.get("extras_total")))
    subtotal = _money(
        subtotal_override
        if subtotal_override is not None
        else _to_decimal(totals.get("subtotal", totals.get("toplam")))
    )
    tax_rate = _to_decimal(
        tax_rate_override
        if tax_rate_override is not None
        else totals.get("tax_rate", "0")
    )
    tax_amount = _money(
        tax_amount_override
        if tax_amount_override is not None
        else _to_decimal(totals.get("tax_amount", totals.get("kdv")))
    )
    grand_total = _money(
        grand_total_override
        if grand_total_override is not None
        else _to_decimal(totals.get("grand_total", totals.get("genelToplam")))
    )
    return {
        "systems_total": systems_total,
        "products_total": products_total,
        "extras_total": extras_total,
        "subtotal": subtotal,
        "tax_rate": tax_rate,
        "tax_amount": tax_amount,
        "grand_total": grand_total,
        "currency": currency,
    }


def _project_product_notes(db: Session, *, cart_id: UUID) -> dict[str, str | None]:
    rows = (
        db.query(CartProduct.id, CartProduct.note)
        .filter(CartProduct.cart_id == cart_id)
        .all()
    )
    return {str(product_id): note for product_id, note in rows}


def _line_item_payload(
    row: dict,
    *,
    product_notes: dict[str, str | None] | None = None,
) -> dict:
    item_id = row.get("item_id")
    note = row.get("note")
    if note is None and product_notes and item_id is not None:
        note = product_notes.get(str(item_id))

    return {
        "item_type": str(row.get("item_type") or ""),
        "item_id": item_id,
        "item_name": row.get("item_name"),
        "variant_label": row.get("variant_label"),
        "qty": _to_decimal(row.get("qty", row.get("quantity"))),
        "qty_uom": row.get("qty_uom"),
        "unit_price": _money(_to_decimal(row.get("unit_price"))),
        "total_price": _money(_to_decimal(row.get("total_price"))),
        "price_currency": str(row.get("price_currency") or "TRY"),
        "source_currency": row.get("source_currency"),
        "source_unit_price": _money(_to_decimal(row.get("source_unit_price"))),
        "unit_price_try": _money(_to_decimal(row.get("unit_price_try", row.get("unit_price")))),
        "line_total_try": _money(_to_decimal(row.get("line_total_try", row.get("total_price")))),
        "pricing_uom": row.get("pricing_uom") or row.get("qty_uom"),
        "line_total_formula": row.get("line_total_formula"),
        "pricing_type": row.get("pricing_type"),
        "product_photo_url": row.get("product_photo_url"),
        "note": note,
    }


def build_order_form_pdf_payload(
    db: Session,
    *,
    cart_id: UUID,
) -> dict:
    cart, customer = _get_project_with_customer(db, cart_id=cart_id)
    readiness = get_project_pdf_readiness(db, cart_id=cart_id)
    if not bool(readiness.get("can_generate")):
        raise ValueError("Cart is not ready for PDF")

    snapshot = get_latest_pricing_snapshot(db, cart_id=cart_id)
    pricing_source = "snapshot"
    if snapshot is None:
        generated = build_generated_pricing_snapshot_payload(db, cart_id=cart_id)
        rows = generated.rows
        totals = generated.totals
        pricing_mode = generated.mode
        pricing_source = "generated"
    else:
        rows = snapshot.rows or []
        totals = snapshot.totals or {}
        pricing_mode = snapshot.mode

    product_notes = _project_product_notes(db, cart_id=cart_id)
    systems: list[dict] = []
    products: list[dict] = []
    extras: list[dict] = []

    for row in rows:
        line = _line_item_payload(row, product_notes=product_notes)
        row_type = str(row.get("type") or "")
        if row_type == "system":
            systems.append(line)
        elif row_type == "product":
            products.append(line)
        elif row_type == "extra":
            extras.append(line)

    return {
        "cart": _project_info_payload(
            cart=cart,
            pricing_mode=str(pricing_mode or "default"),
            pricing_source=pricing_source,
        ),
        "customer": _customer_info_payload(customer, customer_id=getattr(cart, "customer_id", None)),
        "content_summary": readiness.get("content_summary") or {},
        "warnings": readiness.get("warnings") or [],
        "systems": systems,
        "products": products,
        "extras": extras,
        "totals": _totals_payload(totals),
    }


def build_product_list_pdf_payload(
    db: Session,
    *,
    cart_id: UUID,
) -> dict:
    cart, customer = _get_project_with_customer(db, cart_id=cart_id)
    readiness = get_project_pdf_readiness(db, cart_id=cart_id)

    product_rows = (
        db.query(CartProduct)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.is_active == True,  # noqa: E712
        )
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )
    if not product_rows:
        raise ValueError("Projede aktif urun kalemi bulunmuyor.")

    products: list[dict] = []
    products_total = Decimal("0")
    currency = "TRY"
    for row in product_rows:
        qty = _to_decimal(getattr(row, "quantity", None))
        unit_price = _money(_to_decimal(getattr(row, "unit_price", None)))
        line_total = _money(qty * unit_price)
        price_currency = str(getattr(row, "price_currency", None) or "TRY")
        currency = price_currency or currency
        products_total += line_total
        products.append(
            {
                "item_type": "product",
                "item_id": row.id,
                "item_name": getattr(row, "product_name_snapshot", None) or getattr(getattr(row, "product", None), "name", None),
                "variant_label": getattr(row, "variant_label_snapshot", None)
                or getattr(getattr(row, "product_variant", None), "label", None),
                "qty": qty,
                "qty_uom": getattr(row, "unit_snapshot", None) or getattr(getattr(row, "product", None), "unit", "adet"),
                "unit_price": unit_price,
                "total_price": line_total,
                "price_currency": price_currency,
                "source_currency": price_currency,
                "source_unit_price": unit_price,
                "unit_price_try": unit_price,
                "line_total_try": line_total,
                "pricing_uom": getattr(row, "unit_snapshot", None) or getattr(getattr(row, "product", None), "unit", "adet"),
                "line_total_formula": "quantity * unit_price_try",
                "pricing_type": getattr(row, "pricing_type_snapshot", None)
                or getattr(getattr(row, "product", None), "pricing_type", "adetli"),
                "product_photo_url": getattr(row, "product_photo_url_snapshot", None)
                or getattr(getattr(row, "product", None), "photo_url", None),
                "note": getattr(row, "note", None),
            }
        )

    products_total = _money(products_total)
    tax_rate = PDF_TAX_RATE
    tax_amount = _money(products_total * tax_rate)
    grand_total = _money(products_total + tax_amount)

    warnings = list(readiness.get("warnings") or [])
    if not bool((readiness.get("content_summary") or {}).get("has_systems")):
        message = "Bu urun listesi optimizasyon gerektirmez."
        if message not in warnings:
            warnings.append(message)

    return {
        "cart": _project_info_payload(
            cart=cart,
            pricing_mode="default",
            pricing_source="generated",
        ),
        "customer": _customer_info_payload(customer, customer_id=getattr(cart, "customer_id", None)),
        "content_summary": readiness.get("content_summary") or {},
        "warnings": warnings,
        "products": products,
        "totals": _totals_payload(
            {},
            products_total_override=products_total,
            subtotal_override=products_total,
            tax_rate_override=tax_rate,
            tax_amount_override=tax_amount,
            grand_total_override=grand_total,
            currency=currency,
        ),
    }
