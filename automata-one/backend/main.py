import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

from app.db.base import Base
import app.models.app_user
import app.models.cart
import app.models.customer
import app.models.glass_type
import app.models.other_material
import app.models.profile
import app.models.system
import app.models.calculation_helper
import app.models.inventory
import app.models.inventory_config
import app.models.cart_profile_deduction
import app.models.cart_folder
import app.models.other_material_variant
import app.models.cart_optimization
import app.models.bulk_optimization
import app.models.order_pricing_snapshot
import app.models.cart_approval_runtime
import app.models.order
import app.models.order_code
import app.models.order_history
import app.models.production_stage
import app.models.order_production_stage
import app.models.order_version
import app.models.change_order
import app.models.customer_group
import app.models.price_list
import app.models.currency_rate
import app.models.order_discount
import app.models.order_delivery
import app.models.order_payment
import app.models.notification
import app.models.notification_config
import app.models.notification_email_job
import app.models.order_note
import app.models.activity
import app.models.product
import app.models.product_variant
import app.models.cart_product

from fastapi import FastAPI, APIRouter
from app.routes.system import router as system_router 
from app.routes.cart import router as cart_router
from app.routes.catalog import public_router as catalog_browse_router
from app.routes.catalog import router as catalog_router
from app.routes.system_variant import router as variant_router
from app.routes.subchildren import router as subchild_router
from app.routes.auth import router as auth_router
from app.routes.customer import router as customer_router
from app.routes.dealers import router as dealers_router
from app.routes.auth_extra import router as auth_extra_router
from app.routes import color
from app.routes import me_profile_picture as me_pp_routes
from app.routes import me_pdf_titles as me_pdf_titles_routes
from app.routes import me_pdf_brands as me_pdf_brands_routes
from app.routes import me_cart_code as me_cart_code_routes
from app.routes import me_calculation_helper as me_calc_routes
from app.routes import profile_pricing as profile_pricing_routes
from app.routes.inventory import router as inventory_router
from app.routes.cart_folder import router as cart_folder_router
from app.routes.bulk_optimization import router as bulk_optimization_router
from app.routes.order import router as order_router
from app.routes.production_stage import router as production_stage_router
from app.routes.customer_group import router as customer_group_router
from app.routes.price_list import router as price_list_router
from app.routes.currency_rate import router as currency_rate_router
from app.routes.notification import router as notification_router
from app.routes.report import router as report_router
from app.routes.product import router as product_router
from app.routes.pricing import router as pricing_router
from app.routes.activity import router as activity_router

from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles
from app.core.config import MEDIA_ROOT
from pathlib import Path
from app.core.config import settings
from app.core.exceptions import (
    FailedStockTxError,
    InProgressStockTxError,
    InsufficientStockError,
    PriceSyncRequiredError,
    CartLockedError,
)
from app.db.session import SessionLocal
from app.services import notification as notification_service

Path(MEDIA_ROOT).mkdir(parents=True, exist_ok=True)
logger = logging.getLogger(__name__)


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int, minimum: int) -> int:
    raw = os.getenv(name)
    if raw is None:
        return max(default, minimum)
    try:
        return max(int(raw), minimum)
    except Exception:
        return max(default, minimum)


def _notification_worker_enabled() -> bool:
    # Keep background worker off for test DB runs unless explicitly enabled.
    default_enabled = not bool(os.getenv("DATABASE_URL_TEST"))
    return _env_bool("NOTIFICATION_EMAIL_WORKER_ENABLED", default_enabled)


def _notification_worker_interval_seconds() -> int:
    return _env_int("NOTIFICATION_EMAIL_WORKER_INTERVAL_SECONDS", 30, 5)


def _notification_worker_batch_size() -> int:
    return _env_int("NOTIFICATION_EMAIL_WORKER_BATCH_SIZE", 100, 1)


async def _run_notification_email_worker(app_instance: FastAPI) -> None:
    interval_seconds = _notification_worker_interval_seconds()
    batch_size = _notification_worker_batch_size()
    stop_event = app_instance.state.notification_email_worker_stop
    logger.info(
        "Notification email worker started (interval=%ss, batch=%s)",
        interval_seconds,
        batch_size,
    )

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            break
        except asyncio.TimeoutError:
            pass

        db = SessionLocal()
        try:
            result = notification_service.process_email_jobs(db, limit=batch_size)
            db.commit()
            processed = int(result.get("processed", 0))
            if processed > 0:
                logger.info(
                    "Notification email worker processed=%s sent=%s failed=%s dead_letter=%s",
                    processed,
                    int(result.get("sent", 0)),
                    int(result.get("failed", 0)),
                    int(result.get("dead_letter", 0)),
                )
        except Exception:
            db.rollback()
            logger.exception("Notification email worker loop failed")
        finally:
            db.close()

    logger.info("Notification email worker stopped")


async def _start_notification_email_worker(app_instance: FastAPI) -> None:
    app_instance.state.notification_email_worker_task = None
    app_instance.state.notification_email_worker_stop = asyncio.Event()
    if not _notification_worker_enabled():
        logger.info("Notification email worker is disabled")
        return
    app_instance.state.notification_email_worker_task = asyncio.create_task(
        _run_notification_email_worker(app_instance)
    )


async def _stop_notification_email_worker(app_instance: FastAPI) -> None:
    task = getattr(app_instance.state, "notification_email_worker_task", None)
    stop_event = getattr(app_instance.state, "notification_email_worker_stop", None)
    if task is None:
        return
    if stop_event is not None:
        stop_event.set()
    with suppress(asyncio.TimeoutError, asyncio.CancelledError):
        await asyncio.wait_for(task, timeout=10)
    if not task.done():
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    await _start_notification_email_worker(app_instance)
    try:
        yield
    finally:
        await _stop_notification_email_worker(app_instance)


app = FastAPI(lifespan=lifespan)


@app.exception_handler(CartLockedError)
def handle_cart_locked(_, exc: CartLockedError):
    return JSONResponse(status_code=409, content={"detail": str(exc) or "Cart is locked"})


@app.exception_handler(InsufficientStockError)
def handle_insufficient_stock(_, exc: InsufficientStockError):
    return JSONResponse(
        status_code=409,
        content={
            "detail": str(exc) or "Insufficient stock",
            "shortages": exc.shortages,
        },
    )


@app.exception_handler(InProgressStockTxError)
def handle_in_progress_stock_tx(_, exc: InProgressStockTxError):
    return JSONResponse(status_code=409, content={"detail": str(exc) or "Inventory transaction in progress"})


@app.exception_handler(FailedStockTxError)
def handle_failed_stock_tx(_, exc: FailedStockTxError):
    return JSONResponse(status_code=409, content={"detail": str(exc) or "Inventory transaction failed"})


@app.exception_handler(PriceSyncRequiredError)
def handle_price_sync_required(_, exc: PriceSyncRequiredError):
    return JSONResponse(status_code=409, content={"detail": str(exc) or "Cart prices must be synchronized"})


app.mount("/static", StaticFiles(directory=MEDIA_ROOT), name="static")

cors_kwargs = {
    "allow_origins": settings.BACKEND_CORS_ORIGINS,
    "allow_credentials": True,
    "allow_methods": ["*"],
    "allow_headers": ["*"],
    "expose_headers": ["*"],
}

if settings.BACKEND_CORS_ORIGIN_REGEX:
    cors_kwargs["allow_origin_regex"] = settings.BACKEND_CORS_ORIGIN_REGEX

app.add_middleware(
    CORSMiddleware,
    **cors_kwargs,
)

debug_router = APIRouter()

@debug_router.get("/__cors_debug")
def cors_debug():
    return {
        "BACKEND_CORS_ORIGINS": settings.BACKEND_CORS_ORIGINS,
        "BACKEND_CORS_ORIGINS_RAW": getattr(settings, "BACKEND_CORS_ORIGINS_RAW", None),
        "BACKEND_CORS_ORIGIN_REGEX": getattr(settings, "BACKEND_CORS_ORIGIN_REGEX", None),
        "FRONTEND_URL": settings.FRONTEND_URL,
        "SAMESITE": settings.REFRESH_COOKIE_SAMESITE,
        "DOMAIN": settings.REFRESH_COOKIE_DOMAIN,
    }

# en altta veya router tanımlarının yanında
app.include_router(debug_router, prefix="/api")




# Core resource routes
app.include_router(auth_router)
app.include_router(auth_extra_router)
app.include_router(me_pp_routes.router)
app.include_router(me_pdf_titles_routes.router)
app.include_router(me_pdf_brands_routes.router)
app.include_router(me_cart_code_routes.router)
app.include_router(me_calc_routes.router)
app.include_router(profile_pricing_routes.router)
app.include_router(dealers_router)
app.include_router(customer_router)
app.include_router(catalog_browse_router)
app.include_router(subchild_router)
app.include_router(cart_router)
app.include_router(activity_router)
app.include_router(cart_folder_router)
app.include_router(bulk_optimization_router)
app.include_router(system_router)
app.include_router(variant_router)
app.include_router(inventory_router)
app.include_router(order_router)
app.include_router(production_stage_router)
app.include_router(customer_group_router)
app.include_router(price_list_router)
app.include_router(currency_rate_router)
app.include_router(notification_router)
app.include_router(report_router)
app.include_router(product_router)
app.include_router(pricing_router)

app.include_router(color.router)
app.include_router(catalog_router)
