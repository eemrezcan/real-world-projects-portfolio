from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import UUID, uuid4

from app.schemas.project_computed_system import ComputedSystemSubmitRequest
from app.services.project_computed_system import (
    PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION,
    ProjectComputedSystemContractError,
    ProjectComputedSystemService,
    build_project_computed_checksum_payload,
    count_legacy_computed_payload_reference_gaps,
    clear_project_computed_system_metrics,
    get_project_computed_system_metrics_snapshot,
)


class _FakeProjectComputedSystem:
    def __init__(self, **kwargs) -> None:
        for key, value in kwargs.items():
            setattr(self, key, value)


class ProjectComputedSystemServiceTests(TestCase):
    def setUp(self) -> None:
        clear_project_computed_system_metrics()

    def tearDown(self) -> None:
        clear_project_computed_system_metrics()

    def _surface(self, *, subchild_id, source_item_id):
        return SimpleNamespace(
            subchild_id=subchild_id,
            sellable_surface={
                "items": [
                    {
                        "definition_id": str(source_item_id),
                        "label": "Sensor Item",
                    }
                ],
                "calc_rules": [],
                "calc_variables": [],
                "derived_variables": [],
                "formulas": [],
            },
            composition={"local_source": {"subchild_id": str(subchild_id)}},
        )

    def _build_payload(self, *, service, subchild_id, source_item_id, current_surface, checksum=None):
        payload_data = {
            "subchild_id": str(subchild_id),
            "inputs": {"genislik": 1200, "yukseklik": 1400},
            "computed_payload": {
                "line_items": [
                    {
                        "source_item_id": str(source_item_id),
                        "quantity": 1,
                        "unit": "ADET",
                        "unit_price": 100,
                        "total_price": 100,
                        "inputs": {"length": 5},
                    }
                ],
                "measurements": {"kesim_olcusu": 1192},
                "quantities": {"adet": 1},
                "totals": {"grand_total": 100},
            },
            "client_context": {
                "formula_engine": "frontend",
                "formula_engine_version": "1.0.0",
                "client_calculation_checksum": checksum or "pending",
            },
        }
        provisional_payload = ComputedSystemSubmitRequest.parse_obj(payload_data)
        payload_data["client_context"]["client_calculation_checksum"] = (
            checksum
            or service._build_current_surface_checksum(
                payload=provisional_payload,
                current_surface=current_surface,
            )
        )
        return ComputedSystemSubmitRequest.parse_obj(payload_data)

    def test_submit_persists_payload_without_full_recompute(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        project_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        subchild_id = uuid4()
        source_item_id = uuid4()
        current_surface = self._surface(
            subchild_id=subchild_id,
            source_item_id=source_item_id,
        )
        payload = self._build_payload(
            service=service,
            subchild_id=subchild_id,
            source_item_id=source_item_id,
            current_surface=current_surface,
        )

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=SimpleNamespace(id=project_id, created_by=actor.id),
        ), patch.object(
            service.sellable_surface_service,
            "build_sellable_surface",
            return_value=current_surface,
        ), patch(
            "app.services.project_computed_system.ProjectComputedSystem",
            _FakeProjectComputedSystem,
        ):
            result = service.submit(
                project_id=project_id,
                payload=payload,
                actor=actor,
            )

        persisted_row = db.add.call_args.args[0]
        metrics = get_project_computed_system_metrics_snapshot()
        self.assertEqual(str(persisted_row.project_id), str(project_id))
        self.assertEqual(str(persisted_row.terminal_subchild_id), str(subchild_id))
        self.assertIsNone(persisted_row.catalog_snapshot_id)
        self.assertEqual(
            persisted_row.client_context["submitted_inputs"],
            {"genislik": 1200, "yukseklik": 1400},
        )
        self.assertEqual(
            persisted_row.client_context["checksum_recipe_version"],
            PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION,
        )
        self.assertEqual(
            persisted_row.candidate_fingerprint,
            payload.client_context.client_calculation_checksum,
        )
        db.commit.assert_called_once()
        db.refresh.assert_called_once_with(persisted_row)
        self.assertEqual(result.project_id, str(project_id))
        self.assertEqual(result.subchild_id, str(subchild_id))
        self.assertEqual(
            str(result.computed_payload.line_items[0].source_item_id),
            str(source_item_id),
        )
        self.assertEqual(metrics["computed_submit:submitted"], 1)

    def test_submit_rejects_invalid_reference_ids(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        project_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        subchild_id = uuid4()
        source_item_id = uuid4()
        current_surface = self._surface(
            subchild_id=subchild_id,
            source_item_id=uuid4(),
        )
        payload = self._build_payload(
            service=service,
            subchild_id=subchild_id,
            source_item_id=source_item_id,
            current_surface=current_surface,
        )

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=SimpleNamespace(id=project_id, created_by=actor.id),
        ), patch.object(
            service.sellable_surface_service,
            "build_sellable_surface",
            return_value=current_surface,
        ):
            with self.assertRaises(ProjectComputedSystemContractError) as ctx:
                service.submit(project_id=project_id, payload=payload, actor=actor)

        metrics = get_project_computed_system_metrics_snapshot()
        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.code, "INVALID_REFERENCE_ID")
        self.assertEqual(metrics["computed_submit:invalid_reference_id"], 1)
        db.add.assert_not_called()

    def test_submit_returns_stale_sellable_surface_when_checksum_mismatches(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        project_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        subchild_id = uuid4()
        source_item_id = uuid4()
        current_surface = self._surface(
            subchild_id=subchild_id,
            source_item_id=source_item_id,
        )
        payload = self._build_payload(
            service=service,
            subchild_id=subchild_id,
            source_item_id=source_item_id,
            current_surface=current_surface,
            checksum="sha256:stale",
        )

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=SimpleNamespace(id=project_id, created_by=actor.id),
        ), patch.object(
            service.sellable_surface_service,
            "build_sellable_surface",
            return_value=current_surface,
        ):
            with self.assertRaises(ProjectComputedSystemContractError) as ctx:
                service.submit(project_id=project_id, payload=payload, actor=actor)

        metrics = get_project_computed_system_metrics_snapshot()
        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "STALE_SELLABLE_SURFACE")
        self.assertEqual(metrics["computed_submit:stale_sellable_surface"], 1)
        db.add.assert_not_called()

    def test_checksum_recipe_payload_is_canonical_and_deterministic(self) -> None:
        service = ProjectComputedSystemService(MagicMock())
        subchild_id = UUID("11111111-1111-1111-1111-111111111111")
        source_item_id = UUID("22222222-2222-2222-2222-222222222222")
        current_surface = self._surface(
            subchild_id=subchild_id,
            source_item_id=source_item_id,
        )
        payload = self._build_payload(
            service=service,
            subchild_id=subchild_id,
            source_item_id=source_item_id,
            current_surface=current_surface,
        )

        recipe_payload = build_project_computed_checksum_payload(
            payload=payload,
            current_surface=current_surface,
        )
        checksum = service._build_current_surface_checksum(
            payload=payload,
            current_surface=current_surface,
        )

        self.assertEqual(
            recipe_payload,
            {
                "subchild_id": str(subchild_id),
                "inputs": {"genislik": 1200, "yukseklik": 1400},
                "formula_engine": "frontend",
                "formula_engine_version": "1.0.0",
                "sellable_surface": current_surface.sellable_surface,
            },
        )
        self.assertEqual(
            checksum,
            "sha256:cc7d65d416ed2933684c5b1f66759bd612ae9cd26c9cdd2873afcbf11f856638",
        )

    def test_submit_blocks_forbidden_project_access(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        project_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        subchild_id = uuid4()
        source_item_id = uuid4()
        current_surface = self._surface(
            subchild_id=subchild_id,
            source_item_id=source_item_id,
        )
        payload = self._build_payload(
            service=service,
            subchild_id=subchild_id,
            source_item_id=source_item_id,
            current_surface=current_surface,
        )

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=SimpleNamespace(id=project_id, created_by=uuid4()),
        ):
            with self.assertRaises(ProjectComputedSystemContractError) as ctx:
                service.submit(project_id=project_id, payload=payload, actor=actor)

        metrics = get_project_computed_system_metrics_snapshot()
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertEqual(ctx.exception.code, "FORBIDDEN")
        self.assertEqual(metrics["computed_submit:forbidden"], 1)
        db.add.assert_not_called()

    def test_get_maps_storage_terminal_subchild_id_to_public_subchild_id(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        project_id = uuid4()
        computed_system_id = uuid4()
        subchild_id = uuid4()
        source_item_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        row = SimpleNamespace(
            id=computed_system_id,
            project_id=project_id,
            terminal_subchild_id=subchild_id,
            catalog_snapshot_id=None,
            computed_payload={
                "line_items": [
                    {
                        "source_item_id": str(source_item_id),
                        "quantity": 1,
                        "unit": "ADET",
                        "total_price": 100,
                        "inputs": {},
                    }
                ],
                "measurements": {"gross_area": 12.4},
                "quantities": {"panel_count": 4},
                "totals": {"grand_total": 100},
            },
            client_context={"submitted_inputs": {"gross_area": 12.4}},
            created_at=datetime(2026, 3, 24, 18, 0, tzinfo=timezone.utc),
        )
        db.query.return_value.filter.return_value.first.return_value = row

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=SimpleNamespace(id=project_id, created_by=actor.id),
        ):
            result = service.get(
                project_id=project_id,
                computed_system_id=computed_system_id,
                actor=actor,
            )

        self.assertEqual(result.computed_system_id, str(computed_system_id))
        self.assertEqual(result.subchild_id, str(subchild_id))
        self.assertEqual(result.inputs["gross_area"], 12.4)
        self.assertEqual(result.computed_payload.quantities["panel_count"], 4)

    def test_get_returns_project_not_found_when_project_is_missing(self) -> None:
        db = MagicMock()
        service = ProjectComputedSystemService(db)
        actor = SimpleNamespace(id=uuid4(), role="dealer")

        with patch(
            "app.services.project_computed_system.get_project",
            return_value=None,
        ):
            with self.assertRaises(ProjectComputedSystemContractError) as ctx:
                service.get(
                    project_id=uuid4(),
                    computed_system_id=uuid4(),
                    actor=actor,
                )

        self.assertEqual(ctx.exception.status_code, 404)
        self.assertEqual(ctx.exception.code, "PROJECT_NOT_FOUND")

    def test_legacy_payload_reference_gap_counter_detects_item_key_only_rows(self) -> None:
        self.assertEqual(
            count_legacy_computed_payload_reference_gaps(
                {
                    "line_items": [
                        {"item_key": "legacy-a"},
                        {"item_key": "legacy-b", "source_item_id": ""},
                        {"item_key": "legacy-c", "source_item_id": str(uuid4())},
                    ]
                }
            ),
            2,
        )
