from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Callable

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

DEFAULT_TEST_DATABASE_URL = "sqlite+pysqlite:///:memory:"
_effective_test_database_url = (
    os.getenv("DATABASE_URL_TEST")
    or os.getenv("DATABASE_URL")
    or DEFAULT_TEST_DATABASE_URL
)

# Keep the README test contract working even when only DATABASE_URL_TEST is provided.
os.environ.setdefault("DATABASE_URL", _effective_test_database_url)
os.environ.setdefault("DATABASE_URL_TEST", _effective_test_database_url)

from app.services import project_approval
from app.services import project_pricing


@pytest.fixture(autouse=True)
def reset_contract_runtime_state() -> Iterator[None]:
    runtime_backend = project_approval._RUNTIME_STATE_BACKEND
    observability_backend = project_approval._OBSERVABILITY_BACKEND
    retry_backend = project_pricing._RETRY_COOLDOWN_BACKEND
    project_approval.clear_project_approval_runtime_state()
    try:
        yield
    finally:
        project_approval.clear_project_approval_runtime_state()
        project_approval._RUNTIME_STATE_BACKEND = runtime_backend
        project_approval._OBSERVABILITY_BACKEND = observability_backend
        project_pricing._RETRY_COOLDOWN_BACKEND = retry_backend


@pytest.fixture
def client_factory() -> Iterator[Callable[[FastAPI], TestClient]]:
    clients: list[TestClient] = []

    def _factory(app: FastAPI) -> TestClient:
        client = TestClient(app)
        clients.append(client)
        return client

    try:
        yield _factory
    finally:
        for client in clients:
            client.close()
