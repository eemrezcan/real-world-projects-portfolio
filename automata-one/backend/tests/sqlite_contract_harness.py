from __future__ import annotations

import importlib
import json
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID as PythonUUID

from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

_SQLITE_COMPAT_REGISTERED = False
_MODEL_REGISTRY_LOADED = False


def _sqlite_array_bind_processor(self, dialect):
    del dialect

    def process(value):
        if value is None:
            return None
        return json.dumps([str(item) for item in value])

    return process


def _sqlite_array_result_processor(self, dialect, coltype):
    del dialect, coltype

    def process(value):
        if value is None:
            return None
        raw_items = json.loads(value)
        item_type = getattr(self, "item_type", None)
        if isinstance(item_type, PGUUID):
            return [PythonUUID(str(item)) for item in raw_items]
        return list(raw_items)

    return process


def ensure_sqlite_contract_compat() -> None:
    global _SQLITE_COMPAT_REGISTERED
    if _SQLITE_COMPAT_REGISTERED:
        return

    @compiles(PGUUID, "sqlite")
    def _compile_uuid_for_sqlite(type_, compiler, **kwargs):
        del type_, compiler, kwargs
        return "TEXT"

    @compiles(JSONB, "sqlite")
    def _compile_jsonb_for_sqlite(type_, compiler, **kwargs):
        del type_, compiler, kwargs
        return "TEXT"

    @compiles(ARRAY, "sqlite")
    def _compile_array_for_sqlite(type_, compiler, **kwargs):
        del type_, compiler, kwargs
        return "TEXT"

    ARRAY.bind_processor = _sqlite_array_bind_processor
    ARRAY.result_processor = _sqlite_array_result_processor
    _SQLITE_COMPAT_REGISTERED = True


def ensure_contract_model_registry() -> None:
    global _MODEL_REGISTRY_LOADED
    if _MODEL_REGISTRY_LOADED:
        return

    for path in sorted(Path("app/models").glob("*.py")):
        if path.name.startswith("__"):
            continue
        importlib.import_module(f"app.models.{path.stem}")

    _MODEL_REGISTRY_LOADED = True


ensure_sqlite_contract_compat()
ensure_contract_model_registry()

from app.db.base import Base
from app.models.app_user import AppUser
from app.models.color import Color
from app.models.customer import Customer
from app.models.customer_group import CustomerGroup
from app.models.price_list import PriceList
from app.models.project import Project, ProjectComputedSystem, ProjectSystem
from app.models.project_folder import ProjectFolder
from app.models.system import System, SystemLineageNode, SystemVariant

CONTRACT_SQLITE_TABLES = (
    PriceList.__table__,
    CustomerGroup.__table__,
    AppUser.__table__,
    Customer.__table__,
    ProjectFolder.__table__,
    Color.__table__,
    System.__table__,
    SystemVariant.__table__,
    SystemLineageNode.__table__,
    Project.__table__,
    ProjectSystem.__table__,
    ProjectComputedSystem.__table__,
)


class SQLiteContractHarness:
    """Portable SQLite harness for DB-backed contract integration tests."""

    def __init__(self) -> None:
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        self.SessionLocal = sessionmaker(
            bind=self.engine,
            autocommit=False,
            autoflush=False,
            expire_on_commit=False,
        )
        Base.metadata.create_all(self.engine, tables=list(CONTRACT_SQLITE_TABLES))

    @contextmanager
    def session_scope(self) -> Generator[Session, None, None]:
        db = self.SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def get_db_override(self) -> Generator[Session, None, None]:
        db = self.SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def dispose(self) -> None:
        self.engine.dispose()
