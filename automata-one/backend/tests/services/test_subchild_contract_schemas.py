from __future__ import annotations

import json
from unittest import TestCase
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.project_computed_system import (
    ComputedLineItemInput,
    ComputedSystemReadModel,
    ComputedSystemSubmitRequest,
)
from app.schemas.system import (
    InheritanceSelectionModel,
    SellableSurfaceReadModel,
    SubchildCreateRequest,
)


class SubchildContractSchemaTests(TestCase):
    def test_inheritance_selection_requires_selected_ids_for_selected_buckets(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            InheritanceSelectionModel(
                profile_items="selected",
                glass_items="none",
                other_material_items="none",
                remote_items="none",
                calc_rules="none",
                calc_variables="none",
                derived_variables="none",
                selected_ids={},
            )

        self.assertIn("selected_ids.profile_items is required", str(ctx.exception))

    def test_subchild_create_request_rejects_ids_for_non_selected_bucket(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            SubchildCreateRequest(
                name="Alt Kasa",
                is_sellable=False,
                inheritance=InheritanceSelectionModel(
                    profile_items="all",
                    glass_items="none",
                    other_material_items="none",
                    remote_items="none",
                    calc_rules="none",
                    calc_variables="none",
                    derived_variables="none",
                    selected_ids={"profile_items": [uuid4()]},
                ),
            )

        self.assertIn("selected_ids.profile_items must be empty", str(ctx.exception))

    def test_sellable_surface_requires_sellable_true(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            SellableSurfaceReadModel(
                subchild_id=uuid4(),
                is_sellable=False,
                depth=2,
                sellable_surface={"items": []},
                composition={"inherited_sources": [], "local_source": {}},
            )

        self.assertIn("sellable surface requires is_sellable=true", str(ctx.exception))

    def test_computed_line_item_requires_source_or_legacy_item_key(self) -> None:
        with self.assertRaises(ValidationError) as ctx:
            ComputedLineItemInput(
                quantity=1,
                unit="ADET",
                total_price=100,
                inputs={},
            )

        self.assertIn("source_item_id or item_key is required", str(ctx.exception))

    def test_computed_submit_request_bridges_legacy_terminal_subchild_id(self) -> None:
        subchild_id = uuid4()
        payload = ComputedSystemSubmitRequest.parse_obj(
            {
                "candidate_token": "opaque-signed-token-value",
                "terminal_subchild_id": str(subchild_id),
                "inputs": {"genislik": 1200},
                "computed_payload": {
                    "line_items": [
                        {
                            "item_key": "m_sensor",
                            "quantity": 1,
                            "unit": "ADET",
                            "unit_price": 100,
                            "total_price": 100,
                            "inputs": {"length": 5},
                        }
                    ],
                    "measurements": {"genislik": 1200},
                    "quantities": {"adet": 1},
                    "totals": {"genel_toplam": 100},
                    "currency": "TRY",
                },
                "client_context": {
                    "formula_engine": "frontend",
                    "formula_engine_version": "1.0.0",
                    "client_calculation_checksum": "sha256:abc123",
                },
            }
        )

        self.assertEqual(payload.subchild_id, str(subchild_id))
        self.assertEqual(payload.terminal_subchild_id, str(subchild_id))
        serialized = json.loads(payload.json(exclude_none=True))
        self.assertEqual(serialized["subchild_id"], str(subchild_id))
        self.assertEqual(serialized["inputs"]["genislik"], 1200)
        self.assertNotIn("terminal_subchild_id", serialized)
        self.assertNotIn("candidate_token", serialized)
        self.assertNotIn("item_key", serialized["computed_payload"]["line_items"][0])
        self.assertNotIn("currency", serialized["computed_payload"])

    def test_computed_read_model_serializes_subchild_id_publicly(self) -> None:
        computed_system_id = uuid4()
        project_id = uuid4()
        subchild_id = uuid4()

        model = ComputedSystemReadModel.parse_obj(
            {
                "computed_system_id": str(computed_system_id),
                "project_id": str(project_id),
                "terminal_subchild_id": str(subchild_id),
                "computed_payload": {
                    "line_items": [
                        {
                            "item_key": "m_sensor",
                            "quantity": 1,
                            "unit": "ADET",
                            "unit_price": 100,
                            "total_price": 100,
                            "inputs": {},
                        }
                    ],
                    "measurements": {"genislik": 1200},
                    "totals": {"genel_toplam": 100},
                    "currency": "TRY",
                },
                "created_at": "2026-03-24T18:00:00Z",
            }
        )

        serialized = json.loads(model.json(exclude_none=True))
        self.assertEqual(serialized["computed_system_id"], str(computed_system_id))
        self.assertEqual(serialized["project_id"], str(project_id))
        self.assertEqual(serialized["subchild_id"], str(subchild_id))
        self.assertEqual(serialized["inputs"], {})
        self.assertNotIn("terminal_subchild_id", serialized)
        self.assertNotIn("catalog_snapshot_id", serialized)
