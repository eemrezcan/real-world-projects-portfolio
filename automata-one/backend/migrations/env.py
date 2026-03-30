from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

import os
import sys
import re
from dotenv import load_dotenv
from sqlalchemy.engine import URL

# Proje kökünü PYTHONPATH'e ekle
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))

# .env dosyasını erkenden yükle
load_dotenv()

from app.core.settings import settings
from app.db.base import Base

# Modeller (autogenerate için)
from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.profile import Profile
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.system import System, SystemVariant
import app.models.system_profile_template
import app.models.system_glass_template
import app.models.system_material_template
import app.models.system_remote_template
import app.models.profile_length
import app.models.system_variant_profile_allowed_length
import app.models.cart_variant_profile_allowed_length
import app.models.system_variant_profile_allowed_length_setting
import app.models.cart_variant_profile_allowed_length_setting
from app.models.cart import Cart, CartSystem
import app.models.user_token   # ← eklendi
import app.models.inventory
import app.models.inventory_config
import app.models.cart_profile_deduction
import app.models.cart_folder
import app.models.other_material_variant
import app.models.cart_optimization
import app.models.bulk_optimization
import app.models.order_pricing_snapshot
import app.models.cart_approval_runtime
import app.models.cart_approval_audit_event
import app.models.cart_approval_metric_counter
import app.models.cart_price_sync_retry_cooldown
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
import app.models.product
import app.models.product_variant
import app.models.cart_product


# Alembic Config nesnesi
config = context.config

# Logging yapılandırması
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Autogenerate için metadata
target_metadata = Base.metadata


def _mask_pwd(url: str) -> str:
    """Log/debug için parolayı yıldızlar."""
    try:
        return re.sub(r"(?<=//[^:]+:)[^@]+", "***", url)
    except Exception:
        return url


def get_db_url() -> str:
    """
    Önce .env'den DATABASE_URL'i al, UTF-8 olarak encode edilebiliyorsa onu kullan.
    Değilse POSTGRES_* değişkenlerinden güvenli bir URL yarat (URL.create).
    """
    # 1) .env içindeki DATABASE_URL'i dene
    env_url = os.getenv("DATABASE_URL")
    if env_url:
        try:
            env_url.encode("utf-8")  # UTF-8 kontrolü
            return env_url
        except UnicodeEncodeError:
            # Gizli/Türkçe karakter karışmış; fallback'e geç
            pass

    # 2) Fallback: POSTGRES_* değişkenlerinden güvenli URL oluştur
    user = os.getenv("POSTGRES_USER", "abaysystems_user")
    password = os.getenv("POSTGRES_PASSWORD", "")
    host = os.getenv("POSTGRES_SERVER", "127.0.0.1")
    port = int(os.getenv("POSTGRES_PORT", "5432"))
    database = os.getenv("POSTGRES_DB", "abaysystems_db")

    # URL.create özel karakterleri güvenli biçimde kaçışlar
    url_obj = URL.create(
        "postgresql+psycopg2",
        username=user,
        password=password,
        host=host,
        port=port,
        database=database,
    )
    return str(url_obj)


def run_migrations_offline() -> None:
    """'Offline' modda migration çalıştırır."""
    db_url = get_db_url()
    # print(f"[alembic] offline db_url = { _mask_pwd(db_url) }")  # gerekirse aç

    config.set_main_option("sqlalchemy.url", db_url)
    context.configure(
        url=db_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """'Online' modda migration çalıştırır."""
    db_url = get_db_url()
    # print(f"[alembic] online db_url = { _mask_pwd(db_url) }")  # gerekirse aç

    config.set_main_option("sqlalchemy.url", db_url)

    connectable = engine_from_config(
        config.get_section(config.config_ini_section),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
