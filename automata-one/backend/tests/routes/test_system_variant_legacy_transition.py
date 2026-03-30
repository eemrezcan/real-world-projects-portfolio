import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import catalog as catalog_routes
from app.routes import project as project_routes
from app.routes import system_variant as system_variant_routes
from app.schemas.project_computed_system import ComputedPayload, ComputedSystemReadModel
from app.schemas.system import (
    CanonicalNodeWriteResultModel,
    EffectiveFormulaDefinition,
    EffectiveLineItemDefinition,
    EffectiveSystemReadModel,
    SubchildCreateRequest,
    SubchildDetailReadModel,
    SubchildUpdateRequest,
    SubChildImpactPreviewReadModel,
    SubChildLineageReadModel,
    TerminalCandidateResponse,
    TerminalSubchildRef,
)
from app.services.lineage_resolution import (
    LineageContractError,
    LineageResolutionService,
    clear_legacy_wrapper_telemetry,
    get_legacy_wrapper_telemetry_snapshot,
)


class SystemVariantLegacyTransitionRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        clear_legacy_wrapper_telemetry()
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.lineage_node_id = uuid4()

    def tearDown(self) -> None:
        clear_legacy_wrapper_telemetry()
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def test_legacy_write_routes_return_410_with_successor_metadata(self) -> None:
        self._override_user()

        create_response = self.client.post(
            f"/api/system-variants/{self.lineage_node_id}/sub-children",
            json={
                "display_name": "Branch A",
                "reason_variant_code": "capacity_split",
                "expected_parent_revision": 0,
                "client_mutation_id": "client-00000001",
            },
        )
        update_response = self.client.patch(
            f"/api/system-variants/{self.lineage_node_id}",
            params={"project_id": str(self.project_id)},
            json={"display_name": "Branch B"},
        )
        selection_response = self.client.post(
            f"/api/system-variants/{self.lineage_node_id}/selection",
            params={"project_id": str(self.project_id)},
            json={
                "focused_lineage_node_id": str(self.lineage_node_id),
                "selected_descendant_lineage_node_ids": [str(self.lineage_node_id)],
                "selection_scope": "all_descendants",
                "expected_root_revision": 0,
                "client_mutation_id": "select-00000001",
            },
        )

        self.assertEqual(create_response.status_code, 410)
        self.assertEqual(create_response.headers["Deprecation"], "true")
        self.assertEqual(
            create_response.headers["Link"],
            '</api/canonical/lineage/nodes>; rel="successor-version"',
        )

        self.assertEqual(update_response.status_code, 410)
        self.assertEqual(update_response.headers["Deprecation"], "true")
        self.assertEqual(
            update_response.headers["Link"],
            f'</api/canonical/lineage/nodes/{self.lineage_node_id}>; rel="successor-version"',
        )

        self.assertEqual(selection_response.status_code, 410)
        self.assertEqual(selection_response.headers["Deprecation"], "true")
        self.assertEqual(
            selection_response.headers["Link"],
            (
                f'</api/canonical/lineage/leaves/{self.lineage_node_id}/resolve-effective>; '
                'rel="successor-version"'
            ),
        )

    def test_legacy_ignored_params_are_declared_in_headers(self) -> None:
        self._override_user()

        legacy_tree = SubChildLineageReadModel(
            project_id=self.project_id,
            root_lineage_node_id=self.lineage_node_id,
            cart_revision=4,
            effective_cart_selection_target_lineage_node_id=self.lineage_node_id,
            ancestor_context_lineage_node_ids=[],
            same_source_groups=[],
            mutability_policy_version="phase04.01",
            transition_surface="legacy_wrapper",
            deprecated_params=["include_same_source_groups"],
            successor_endpoints=[
                "/catalog/systems/{system_id}/subchildren",
                "/catalog/subchildren/{subchild_id}/subchildren",
            ],
            warnings=["legacy_wrapper_to_canonical_tree"],
        )
        delete_result = CanonicalNodeWriteResultModel(
            lineage_node_id=self.lineage_node_id,
            system_variant_id=uuid4(),
            lineage_revision=3,
            depth=1,
            warnings=[],
        )

        with patch.object(
            system_variant_routes.LegacySubchildAdapterService,
            "read_legacy_subchild_tree",
            return_value=legacy_tree,
        ), patch.object(
            system_variant_routes.LegacySubchildAdapterService,
            "archive_legacy_subchild",
            return_value=delete_result,
        ):
            browse_response = self.client.get(
                f"/api/system-variants/{self.lineage_node_id}/sub-children",
                params={
                    "project_id": str(self.project_id),
                    "include_same_source_groups": "false",
                },
            )
            delete_response = self.client.delete(
                f"/api/system-variants/{self.lineage_node_id}",
                params={
                    "project_id": str(self.project_id),
                    "lineage_revision": 3,
                    "confirmation_token": "legacy-confirmation-token",
                },
            )

        self.assertEqual(browse_response.status_code, 200)
        self.assertEqual(browse_response.headers["X-Ignored-Params"], "include_same_source_groups")
        self.assertEqual(browse_response.headers["Deprecation"], "true")
        self.assertEqual(browse_response.headers["Sunset"], "migration-window")
        self.assertEqual(
            browse_response.headers["Link"],
            f'</api/subchildren/{self.lineage_node_id}>; rel="successor-version"',
        )
        self.assertEqual(browse_response.json()["transition_surface"], "legacy_wrapper")

        self.assertEqual(delete_response.status_code, 200)
        self.assertEqual(delete_response.headers["X-Ignored-Params"], "project_id,confirmation_token")
        self.assertEqual(
            delete_response.headers["Link"],
            f'</api/canonical/lineage/nodes/{self.lineage_node_id}>; rel="successor-version"',
        )

    def test_impact_preview_route_is_marked_as_transition_only(self) -> None:
        self._override_user()

        preview_result = SubChildImpactPreviewReadModel(
            action="publish_draft",
            target_lineage_node_id=self.lineage_node_id,
            impact_hash="sha256:test",
            requires_confirmation=True,
            confirmation_token="ict_token",
            confirmation_expires_at=datetime.now(timezone.utc),
            transition_surface="approval_transition_only",
            impacted_nodes=[],
            blocking_errors=[],
        )

        with patch.object(
            system_variant_routes.TemplateLineageImpactService,
            "preview_sub_child_impact",
            return_value=preview_result,
        ):
            response = self.client.post(
                f"/api/system-variants/{self.lineage_node_id}/impact-preview",
                params={"project_id": str(self.project_id)},
                json={
                    "action": "publish_draft",
                    "expected_revision": 4,
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(response.headers["Sunset"], "migration-window")
        self.assertEqual(response.json()["transition_surface"], "approval_transition_only")

    def test_retired_legacy_write_routes_record_rollout_telemetry(self) -> None:
        self._override_user()
        create_response = self.client.post(
            f"/api/system-variants/{self.lineage_node_id}/sub-children",
            json={
                "display_name": "Legacy Branch",
                "reason_variant_code": "legacy",
                "expected_parent_revision": 0,
                "client_mutation_id": "legacy-0001",
            },
        )
        selection_response = self.client.post(
            f"/api/system-variants/{self.lineage_node_id}/selection",
            params={"project_id": str(self.project_id)},
            json={
                "focused_lineage_node_id": str(self.lineage_node_id),
                "selected_descendant_lineage_node_ids": [str(self.lineage_node_id)],
                "selection_scope": "all_descendants",
                "expected_root_revision": 0,
                "client_mutation_id": "legacy-0002",
            },
        )

        telemetry_snapshot = get_legacy_wrapper_telemetry_snapshot()
        self.assertEqual(create_response.status_code, 410)
        self.assertEqual(selection_response.status_code, 410)
        self.assertEqual(telemetry_snapshot["legacy_subchild_create_retired_used"], 1)
        self.assertEqual(telemetry_snapshot["legacy_selection_retired_used"], 1)


class SubchildPublicRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.public_router)
        self.client = TestClient(self.app)
        self.system_id = uuid4()
        self.mother_subchild_id = uuid4()
        self.subchild_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def _detail_model(self) -> SubchildDetailReadModel:
        return SubchildDetailReadModel(
            subchild_id=self.subchild_id,
            system_id=self.system_id,
            mother_subchild_id=self.mother_subchild_id,
            name="Alt Kasa",
            depth=1,
            is_sellable=False,
            depth_policy={
                "soft_limit": 7,
                "hard_limit": 9,
                "warning": False,
                "blocked": False,
            },
            inheritance_summary={"profile_items": {"mode": "all", "definition_ids": []}},
            accordion_surface={"inherited": {"profile_items": []}, "local": {"profile_items": []}},
            effective_surface={"profile_item_ids": []},
        )

    def _empty_inheritance(self) -> dict[str, object]:
        return {
            "profile_items": "none",
            "glass_items": "none",
            "other_material_items": "none",
            "remote_items": "none",
            "calc_rules": "none",
            "calc_variables": "none",
            "derived_variables": "none",
            "selected_ids": {},
        }

    def _empty_local_definitions(self) -> dict[str, list[dict[str, object]]]:
        return {
            "profile_items": [],
            "glass_items": [],
            "other_material_items": [],
            "remote_items": [],
            "calc_rules": [],
            "calc_variables": [],
            "derived_variables": [],
        }

    def test_create_root_subchild_public_route_calls_service_with_system_context(self) -> None:
        self._override_user()
        response_model = self._detail_model().copy(update={"mother_subchild_id": None, "depth": 0})

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "create_subchild",
            create=True,
            return_value=response_model,
        ) as service_mock:
            response = self.client.post(
                f"/api/systems/{self.system_id}/subchildren",
                json={
                    "name": "Alt Kasa",
                    "is_sellable": False,
                    "inheritance": {
                        "profile_items": "all",
                        "glass_items": "none",
                        "other_material_items": "none",
                        "remote_items": "none",
                        "calc_rules": "none",
                        "calc_variables": "none",
                        "derived_variables": "none",
                        "selected_ids": {},
                    },
                    "local_definitions": {
                        "profile_items": [],
                        "glass_items": [],
                        "other_material_items": [],
                        "remote_items": [],
                        "calc_rules": [],
                        "calc_variables": [],
                        "derived_variables": [],
                    },
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["system_id"], str(self.system_id))
        self.assertIsNone(response.json()["mother_subchild_id"])
        self.assertEqual(service_mock.call_args.kwargs["system_id"], self.system_id)
        self.assertIsNone(service_mock.call_args.kwargs["mother_subchild_id"])

    def test_create_child_subchild_public_route_calls_service_with_mother_context(self) -> None:
        self._override_user()

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "create_subchild",
            create=True,
            return_value=self._detail_model(),
        ) as service_mock:
            response = self.client.post(
                f"/api/subchildren/{self.mother_subchild_id}/subchildren",
                json={
                    "name": "Alt Kasa",
                    "is_sellable": False,
                    "inheritance": {
                        "profile_items": "all",
                        "glass_items": "none",
                        "other_material_items": "none",
                        "remote_items": "none",
                        "calc_rules": "none",
                        "calc_variables": "none",
                        "derived_variables": "none",
                        "selected_ids": {},
                    },
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["mother_subchild_id"], str(self.mother_subchild_id))
        self.assertIsNone(service_mock.call_args.kwargs["system_id"])
        self.assertEqual(service_mock.call_args.kwargs["mother_subchild_id"], self.mother_subchild_id)

    def test_get_and_patch_subchild_public_routes_return_contract_shape(self) -> None:
        self._override_user()
        response_model = self._detail_model()

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "get_subchild_detail",
            create=True,
            return_value=response_model,
        ) as get_mock, patch.object(
            system_variant_routes.LineageResolutionService,
            "update_subchild",
            create=True,
            return_value=response_model,
        ) as patch_mock:
            detail_response = self.client.get(f"/api/subchildren/{self.subchild_id}")
            patch_response = self.client.patch(
                f"/api/subchildren/{self.subchild_id}",
                json={
                    "name": "Alt Kasa Revize",
                    "expected_depth": 1,
                },
            )

        self.assertEqual(detail_response.status_code, 200)
        self.assertIn("accordion_surface", detail_response.json())
        self.assertEqual(patch_response.status_code, 200)
        self.assertIn("effective_surface", patch_response.json())
        self.assertEqual(get_mock.call_args.kwargs["subchild_id"], self.subchild_id)
        self.assertEqual(patch_mock.call_args.kwargs["subchild_id"], self.subchild_id)

    def test_create_subchild_rejects_invalid_inheritance_selection(self) -> None:
        self._override_user()

        response = self.client.post(
            f"/api/systems/{self.system_id}/subchildren",
            json={
                "name": "Alt Kasa",
                "is_sellable": False,
                "inheritance": {
                    "profile_items": "selected",
                    "glass_items": "none",
                    "other_material_items": "none",
                    "remote_items": "none",
                    "calc_rules": "none",
                    "calc_variables": "none",
                    "derived_variables": "none",
                    "selected_ids": {},
                },
                "local_definitions": self._empty_local_definitions(),
            },
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "INVALID_INHERITANCE_SELECTION")

    def test_get_subchild_detail_preserves_not_found_contract_error(self) -> None:
        self._override_user()

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "get_subchild_detail",
            create=True,
            side_effect=LineageContractError(
                status_code=404,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(self.subchild_id)},
            ),
        ):
            response = self.client.get(f"/api/subchildren/{self.subchild_id}")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "SUBCHILD_NOT_FOUND")

    def test_create_child_subchild_blocks_sellable_mother_with_real_service(self) -> None:
        self._override_user()
        mother_variant = SimpleNamespace(
            system_id=self.system_id,
            calc_config={
                "subchild_contract": {
                    "is_sellable": True,
                    "inheritance": self._empty_inheritance(),
                    "local_definitions": self._empty_local_definitions(),
                }
            },
        )
        mother_node = SimpleNamespace(
            id=self.mother_subchild_id,
            depth=1,
            legacy_system_variant=mother_variant,
        )

        with patch("app.crud.system_variant.get_subchild_node", return_value=mother_node):
            response = self.client.post(
                f"/api/subchildren/{self.mother_subchild_id}/subchildren",
                json={
                    "name": "Blocked Child",
                    "is_sellable": False,
                    "inheritance": self._empty_inheritance(),
                    "local_definitions": self._empty_local_definitions(),
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "SELLABLE_CANNOT_BE_MOTHER")

    def test_patch_subchild_rejects_sellable_non_terminal_transition_with_real_service(self) -> None:
        self._override_user()
        surface = {
            "subchild_id": self.subchild_id,
            "system_id": self.system_id,
            "mother_subchild_id": self.mother_subchild_id,
            "name": "Branch Node",
            "depth": 1,
            "child_count": 2,
            "is_sellable": False,
            "inheritance": self._empty_inheritance(),
            "local_definitions": self._empty_local_definitions(),
            "inherited_by_bucket": self._empty_local_definitions(),
            "effective_by_bucket": self._empty_local_definitions(),
        }
        node = SimpleNamespace(id=self.subchild_id)

        with patch("app.crud.system_variant.get_subchild_node", return_value=node), patch(
            "app.crud.system_variant.build_subchild_definition_surface",
            return_value=surface,
        ), patch(
            "app.crud.system_variant.list_visible_definition_ids",
            return_value={key: [] for key in self._empty_local_definitions()},
        ):
            response = self.client.patch(
                f"/api/subchildren/{self.subchild_id}",
                json={
                    "is_sellable": True,
                    "expected_depth": 1,
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "SELLABLE_ONLY_TERMINAL")

    def test_get_subchild_detail_uses_real_service_surface_assembly(self) -> None:
        self._override_user()
        definition_id = uuid4()
        local_definition_id = uuid4()
        surface = {
            "subchild_id": self.subchild_id,
            "system_id": self.system_id,
            "mother_subchild_id": self.mother_subchild_id,
            "name": "Leaf Node",
            "depth": 2,
            "child_count": 0,
            "is_sellable": False,
            "inheritance": {
                **self._empty_inheritance(),
                "profile_items": "selected",
                "selected_ids": {"profile_items": [definition_id]},
            },
            "local_definitions": {
                **self._empty_local_definitions(),
                "profile_items": [
                    {
                        "definition_id": local_definition_id,
                        "label": "Local Profile",
                    }
                ],
            },
            "inherited_by_bucket": {
                **self._empty_local_definitions(),
                "profile_items": [
                    {
                        "definition_id": definition_id,
                        "label": "Mother Profile",
                        "source_subchild_id": self.mother_subchild_id,
                    }
                ],
            },
            "effective_by_bucket": {
                **self._empty_local_definitions(),
                "profile_items": [
                    {
                        "definition_id": definition_id,
                        "label": "Mother Profile",
                        "source_subchild_id": self.mother_subchild_id,
                    },
                    {
                        "definition_id": local_definition_id,
                        "label": "Local Profile",
                        "source_subchild_id": self.subchild_id,
                    },
                ],
            },
        }
        node = SimpleNamespace(id=self.subchild_id)

        with patch("app.crud.system_variant.get_subchild_node", return_value=node), patch(
            "app.crud.system_variant.build_subchild_definition_surface",
            return_value=surface,
        ), patch(
            "app.crud.system_variant.list_visible_definition_ids",
            return_value={
                **{key: [] for key in self._empty_local_definitions()},
                "profile_items": [definition_id],
            },
        ):
            response = self.client.get(f"/api/subchildren/{self.subchild_id}")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["inheritance_summary"]["profile_items"]["mode"], "selected")
        self.assertEqual(body["accordion_surface"]["inherited"]["profile_items"][0]["editable"], False)
        self.assertEqual(body["accordion_surface"]["local"]["profile_items"][0]["editable"], True)
        self.assertEqual(
            body["effective_surface"]["profile_item_ids"],
            [str(definition_id), str(local_definition_id)],
        )


class SubchildDomainServiceTests(unittest.TestCase):
    def _empty_inheritance(self) -> dict[str, object]:
        return {
            "profile_items": "none",
            "glass_items": "none",
            "other_material_items": "none",
            "remote_items": "none",
            "calc_rules": "none",
            "calc_variables": "none",
            "derived_variables": "none",
            "selected_ids": {},
        }

    def _empty_local_definitions(self) -> dict[str, list[dict[str, object]]]:
        return {
            "profile_items": [],
            "glass_items": [],
            "other_material_items": [],
            "remote_items": [],
            "calc_rules": [],
            "calc_variables": [],
            "derived_variables": [],
        }

    def test_create_subchild_blocks_depth_limit_at_nine(self) -> None:
        service = LineageResolutionService(db=object())
        payload = SubchildCreateRequest.parse_obj(
            {
                "name": "Depth 9",
                "is_sellable": False,
                "inheritance": self._empty_inheritance(),
                "local_definitions": self._empty_local_definitions(),
            }
        )

        with patch.object(
            service,
            "_resolve_create_context",
            return_value=SimpleNamespace(
                system_id=uuid4(),
                mother_subchild_id=uuid4(),
                mother_depth=8,
                mother_is_sellable=False,
            ),
        ):
            with self.assertRaises(LineageContractError) as ctx:
                service.create_subchild(
                    system_id=None,
                    mother_subchild_id=uuid4(),
                    payload=payload,
                    actor=SimpleNamespace(role="dealer"),
                    idempotency_key=None,
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "DEPTH_LIMIT_BLOCKED")

    def test_update_subchild_rejects_sellable_non_terminal_transition(self) -> None:
        service = LineageResolutionService(db=object())
        payload = SubchildUpdateRequest.parse_obj(
            {
                "is_sellable": True,
                "expected_depth": 2,
            }
        )
        context = SimpleNamespace(
            depth=2,
            child_count=1,
            inheritance=self._empty_inheritance(),
            local_definitions=self._empty_local_definitions(),
            visible_definition_ids={key: [] for key in self._empty_local_definitions()},
        )

        with patch.object(service, "_resolve_existing_subchild", return_value=context):
            with self.assertRaises(LineageContractError) as ctx:
                service.update_subchild(
                    subchild_id=uuid4(),
                    payload=payload,
                    actor=SimpleNamespace(role="dealer"),
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "SELLABLE_ONLY_TERMINAL")

    def test_get_subchild_detail_builds_depth_policy_and_effective_surface(self) -> None:
        service = LineageResolutionService(db=object())
        system_id = uuid4()
        mother_subchild_id = uuid4()
        subchild_id = uuid4()
        inherited_id = uuid4()
        local_id = uuid4()
        context = SimpleNamespace(
            node=SimpleNamespace(id=subchild_id),
            system_id=system_id,
            mother_subchild_id=mother_subchild_id,
            name="Detail Node",
            depth=7,
            is_sellable=False,
            child_count=0,
            inheritance={
                **self._empty_inheritance(),
                "profile_items": "selected",
                "selected_ids": {"profile_items": [inherited_id]},
            },
            local_definitions={
                **self._empty_local_definitions(),
                "profile_items": [{"definition_id": local_id, "label": "Local"}],
            },
            visible_definition_ids={key: [] for key in self._empty_local_definitions()},
            inherited_by_bucket={
                **self._empty_local_definitions(),
                "profile_items": [{"definition_id": inherited_id, "label": "Inherited"}],
            },
            effective_by_bucket={
                **self._empty_local_definitions(),
                "profile_items": [
                    {"definition_id": inherited_id, "label": "Inherited"},
                    {"definition_id": local_id, "label": "Local"},
                ],
            },
        )

        with patch.object(service, "_resolve_existing_subchild", return_value=context):
            result = service.get_subchild_detail(
                subchild_id=subchild_id,
                actor=SimpleNamespace(role="dealer"),
            )

        self.assertTrue(result.depth_policy["warning"])
        self.assertFalse(result.depth_policy["blocked"])
        self.assertEqual(
            result.effective_surface["profile_item_ids"],
            [str(inherited_id), str(local_id)],
        )
        self.assertEqual(
            result.inheritance_summary["profile_items"]["definition_ids"],
            [str(inherited_id)],
        )

class HappyPathTransitionIsolationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.public_router)
        self.app.include_router(project_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.user_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self) -> None:
        user = SimpleNamespace(id=self.user_id, role="dealer")
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None
        self.app.dependency_overrides[project_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[project_routes.get_db] = lambda: None

    def test_legacy_preview_apply_not_used_by_new_happy_path(self) -> None:
        self._override_user()
        terminal_subchild_id = uuid4()
        computed_system_id = uuid4()
        candidate_response = TerminalCandidateResponse(
            candidate_token="opaque-signed-token",
            candidate_expires_at="2026-03-24T18:00:00Z",
            catalog_snapshot_id="catalog-snapshot:happy-path",
            terminal_subchild=TerminalSubchildRef(
                subchild_id=str(terminal_subchild_id),
                name="Leaf",
                path=[str(terminal_subchild_id)],
            ),
            effective_system=EffectiveSystemReadModel(
                effective_system_id=str(terminal_subchild_id),
                display_name="Leaf",
                line_item_definitions=[
                    EffectiveLineItemDefinition(
                        item_key="m_leaf",
                        label="Leaf Item",
                        unit="ADET",
                        formula_expression="1",
                        input_schema={"type": "object"},
                    )
                ],
                formula_definitions=[
                    EffectiveFormulaDefinition(
                        formula_key="f_leaf",
                        expression="base",
                        depends_on=["base"],
                    )
                ],
            ),
        )
        computed_response = ComputedSystemReadModel(
            computed_system_id=str(computed_system_id),
            project_id=str(self.project_id),
            subchild_id=str(terminal_subchild_id),
            inputs={"gross_area": 10},
            catalog_snapshot_id="catalog-snapshot:happy-path",
            computed_payload=ComputedPayload.parse_obj(
                {
                    "line_items": [
                        {
                            "source_item_id": str(uuid4()),
                            "quantity": 1,
                            "unit": "ADET",
                            "total_price": 100,
                            "inputs": {},
                        }
                    ],
                    "measurements": {"gross_area": 10},
                    "quantities": {"panel_count": 1},
                    "totals": {"grand_total": 100},
                    "currency": "TRY",
                }
            ),
            created_at="2026-03-24T18:00:00Z",
        )

        with patch.object(
            catalog_routes.TerminalCandidateService,
            "build_terminal_candidate",
            return_value=candidate_response,
        ), patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            return_value=computed_response,
        ), patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "preview_application",
        ) as preview_mock, patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "apply_leaf",
        ) as apply_mock, patch.object(
            system_variant_routes.TemplateLineageImpactService,
            "preview_sub_child_impact",
        ) as impact_preview_mock:
            candidate_http = self.client.get(
                f"/catalog/subchildren/{terminal_subchild_id}/terminal-candidate"
            )
            submit_http = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json={
                    "subchild_id": str(terminal_subchild_id),
                    "inputs": {"gross_area": 10},
                    "computed_payload": {
                        "line_items": [
                            {
                                "source_item_id": str(uuid4()),
                                "quantity": 1,
                                "unit": "ADET",
                                "total_price": 100,
                                "inputs": {},
                            }
                        ],
                        "measurements": {"gross_area": 10},
                        "quantities": {"panel_count": 1},
                        "totals": {"grand_total": 100},
                    },
                    "client_context": {
                        "formula_engine": "frontend",
                        "formula_engine_version": "1.0.0",
                        "client_calculation_checksum": "sha256:happy-path",
                    },
                },
            )

        self.assertEqual(candidate_http.status_code, 200)
        self.assertEqual(submit_http.status_code, 201)
        preview_mock.assert_not_called()
        apply_mock.assert_not_called()
        impact_preview_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
