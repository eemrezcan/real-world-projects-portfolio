from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.schemas.system import CatalogParentRef, CatalogSubchildrenResponse, CatalogSubchildNode
from app.services.catalog_browse import CatalogBrowseContractError
from app.services.lineage_resolution import ResolvedTerminalCandidateInputs
from app.services.terminal_candidate import TerminalCandidateService


class TerminalCandidateServiceTests(TestCase):
    def test_build_terminal_candidate_returns_normalized_effective_system(self) -> None:
        service = TerminalCandidateService(MagicMock())
        system_id = uuid4()
        root_subchild_id = uuid4()
        terminal_subchild_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        expires_at = datetime(2026, 3, 24, 18, 0, tzinfo=timezone.utc)

        with patch.object(
            service.catalog_browse,
            "list_subchild_children",
            return_value=CatalogSubchildrenResponse(
                parent=CatalogParentRef(parent_type="subchild", parent_id=root_subchild_id),
                subchildren=[],
            ),
        ), patch.object(
            service.lineage_resolution,
            "resolve_terminal_candidate_inputs",
            return_value=ResolvedTerminalCandidateInputs(
                lineage_node_id=terminal_subchild_id,
                owning_system_id=system_id,
                owning_system_variant_id=uuid4(),
                subchild_name="Wind Sensor Pack",
                lineage_path=[root_subchild_id, terminal_subchild_id],
                catalog_snapshot_id="catalog-snapshot:abc123",
                effective_payload={
                    "materials": [
                        {
                            "material_id": "m_sensor",
                            "name": "Sensor",
                            "birim": "ADET",
                            "formula_quantity": "1",
                            "input_schema": {"type": "object"},
                        }
                    ],
                    "formulas": [
                        {
                            "formula_id": "f_margin",
                            "expr": "base*1.1",
                            "depends_on": ["base"],
                        }
                    ],
                    "relations": [{"target": "labor"}],
                    "pricing_inputs": {"unit_price_try": 1200},
                },
                effective_payload_digest="sha256:deadbeef",
            ),
        ), patch.object(
            service.token_service,
            "default_expires_at",
            return_value=expires_at,
        ), patch.object(
            service.token_service,
            "mint",
            return_value="candidate-token",
        ) as mint_mock:
            response = service.build_terminal_candidate(
                subchild_id=terminal_subchild_id,
                actor=actor,
            )

        self.assertEqual(response.candidate_token, "candidate-token")
        self.assertEqual(response.catalog_snapshot_id, "catalog-snapshot:abc123")
        self.assertEqual(
            response.terminal_subchild.path,
            [str(system_id), str(root_subchild_id), str(terminal_subchild_id)],
        )
        self.assertEqual(response.effective_system.effective_system_id, str(terminal_subchild_id))
        self.assertEqual(response.effective_system.line_item_definitions[0].item_key, "m_sensor")
        self.assertEqual(response.effective_system.formula_definitions[0].formula_key, "f_margin")
        claims = mint_mock.call_args.args[0]
        self.assertEqual(claims.terminal_subchild_id, str(terminal_subchild_id))
        self.assertEqual(claims.catalog_snapshot_id, "catalog-snapshot:abc123")
        self.assertEqual(claims.fingerprint, "sha256:deadbeef")

    def test_build_terminal_candidate_rejects_non_terminal_node(self) -> None:
        service = TerminalCandidateService(MagicMock())
        parent_id = uuid4()
        branch_id = uuid4()

        with patch.object(
            service.catalog_browse,
            "list_subchild_children",
            return_value=CatalogSubchildrenResponse(
                parent=CatalogParentRef(parent_type="subchild", parent_id=parent_id),
                subchildren=[
                    CatalogSubchildNode(
                        subchild_id=branch_id,
                        name="Branch",
                        is_terminal=False,
                        has_children=True,
                    )
                ],
            ),
        ):
            with self.assertRaises(CatalogBrowseContractError) as ctx:
                service.build_terminal_candidate(
                    subchild_id=parent_id,
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        self.assertEqual(ctx.exception.code, "SUBCHILD_NOT_TERMINAL")
