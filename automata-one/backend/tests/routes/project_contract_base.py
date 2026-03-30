from __future__ import annotations

import unittest
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.api import deps as api_deps
from app.routes import bulk_optimization as bulk_routes
from app.routes import me_calculation_helper as helper_routes
from app.routes import project as project_routes
from app.services import project_approval
from app.services import project_pricing


class ProjectContractRouteTestCase(unittest.TestCase):
    """Shared setup for frozen project route contract regressions."""

    def setUp(self) -> None:
        project_approval._RUNTIME_STATE_BACKEND = "memory"
        project_approval._OBSERVABILITY_BACKEND = "memory"
        project_pricing._RETRY_COOLDOWN_BACKEND = "memory"
        project_approval.clear_project_approval_runtime_state()
        self.app = FastAPI()
        self.app.include_router(project_routes.router)
        self.app.include_router(bulk_routes.router)
        self.app.include_router(helper_routes.router)
        self.client = TestClient(self.app)

        self.dealer_id = uuid4()
        self.project_id = uuid4()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str, user_id=None) -> None:
        user_id = user_id or self.dealer_id

        def _user_override():
            return SimpleNamespace(id=user_id, role=role)

        self.app.dependency_overrides[api_deps.get_current_user] = _user_override
        self.app.dependency_overrides[project_routes.get_current_user] = _user_override
        self.app.dependency_overrides[project_routes.get_db] = lambda: None
        self.app.dependency_overrides[bulk_routes.get_db] = lambda: None
        self.app.dependency_overrides[helper_routes.get_db] = lambda: None

    def _project_row(self, created_by=None):
        return SimpleNamespace(
            id=self.project_id,
            created_by=created_by or self.dealer_id,
            is_teklif=True,
            customer_id=None,
            folder_id=None,
        )
