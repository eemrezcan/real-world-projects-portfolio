"""Frozen contracts: faz-1.4 dealer project read-model projection."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project import (
    DealerInclusionSelectableItemOut,
    DealerProjectDetailOut,
    DealerSystemCompositionSummaryOut,
    DealerSystemInclusionOptionsOut,
    DealerSystemInclusionSelectableItemsOut,
    DealerSystemLabelsOut,
    DealerSystemPriceSummaryOut,
    DealerSystemReadinessFlagsOut,
    DealerSystemSummaryOut,
    ProjectRequirementsDetailedOut,
    SystemBasicOut,
    SystemInProjectOut,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectContractPhase14RouteTests(ProjectContractRouteTestCase):
    def test_dealer_project_detail_uses_dealer_safe_shape(self) -> None:
        self._override_user("dealer")
        dealer_detail = DealerProjectDetailOut(
            id=self.project_id,
            project_name="Demo Proje",
            created_by=self.dealer_id,
            project_kodu="PRJ-1",
            created_at=datetime.now(timezone.utc),
            press_price=None,
            painted_price=None,
            use_project_override=False,
            price_stale=False,
            price_last_synced_at=None,
            customer_name=None,
            company_name=None,
            folder_name=None,
            is_teklif=True,
            paint_status="unknown",
            glass_status="unknown",
            production_status="unknown",
            approval_date=None,
            is_draft_pricing=True,
            pricing_note="draft",
            pricing_snapshot_created_at=None,
            pricing_is_stale=False,
            pricing_stale_since=None,
            systems=[
                DealerSystemSummaryOut(
                    project_system_id=uuid4(),
                    system_variant_id=uuid4(),
                    labels=DealerSystemLabelsOut(system="Sistem", variant="V1"),
                    width_mm=1200,
                    height_mm=1400,
                    quantity=1,
                    variable_values={"kanat": 2.0},
                    inclusion_config=None,
                    inclusion_options=DealerSystemInclusionOptionsOut(
                        selectable_items=DealerSystemInclusionSelectableItemsOut(
                            profiles=[
                                DealerInclusionSelectableItemOut(
                                    label="Kasa Profili",
                                    total_count=2,
                                    included_count=2,
                                    selection_tokens=["inc_token_1", "inc_token_2"],
                                    excluded_tokens=[],
                                )
                            ]
                        )
                    ),
                    composition_summary=DealerSystemCompositionSummaryOut(
                        profiles_total=2,
                        profiles_active=2,
                        glasses_total=1,
                        glasses_active=1,
                        materials_total=1,
                        materials_active=1,
                        remotes_total=0,
                        remotes_active=0,
                    ),
                    price_summary=DealerSystemPriceSummaryOut(
                        currency="TRY",
                        line_total=Decimal("1000.00"),
                    ),
                    readiness_flags=DealerSystemReadinessFlagsOut(
                        stock_is_fresh=True,
                        price_is_stale=False,
                        pricing_is_stale=False,
                    ),
                )
            ],
            products=[],
            products_total=Decimal("0"),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes,
            "build_dealer_project_detail_out",
            return_value=dealer_detail,
        ):
            response = self.client.get(f"/api/projects/{self.project_id}")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("systems", payload)
        self.assertNotIn("technical_requirements", payload)
        self.assertNotIn("profiles", payload["systems"][0])
        self.assertIn("inclusion_options", payload["systems"][0])
        self.assertIn("profiles", payload["systems"][0]["inclusion_options"]["selectable_items"])
        self.assertEqual(
            payload["systems"][0]["inclusion_options"]["selectable_items"]["profiles"][0]["selection_tokens"],
            ["inc_token_1", "inc_token_2"],
        )
        self.assertNotIn("template_id", str(payload["systems"][0]["inclusion_options"]))

    def test_admin_requirements_detailed_surface_remains_available(self) -> None:
        self._override_user("admin", user_id=uuid4())
        requirements_payload = ProjectRequirementsDetailedOut(
            id=self.project_id,
            customer=None,
            profile_color=None,
            glass_color=None,
            systems=[
                SystemInProjectOut(
                    project_system_id=uuid4(),
                    system_variant_id=uuid4(),
                    name="V1",
                    system=SystemBasicOut(
                        id=uuid4(),
                        name="Sistem",
                        description=None,
                        photo_url=None,
                        created_at=datetime.now(timezone.utc),
                        updated_at=datetime.now(timezone.utc),
                    ),
                    width_mm=1200,
                    height_mm=1400,
                    quantity=1,
                    variable_values={},
                    inclusion_config=None,
                    profiles=[],
                    glasses=[],
                    materials=[],
                    remotes=[],
                    stok_guncel=True,
                )
            ],
            products=[],
            products_total=Decimal("0"),
            extra_requirements=[],
            extra_profiles=[],
            extra_glasses=[],
            extra_remotes=[],
            press_price=None,
            painted_price=None,
            use_project_override=False,
            price_stale=False,
            price_last_synced_at=None,
            stok_guncel=True,
            stok_son_guncelleme_tarihi=None,
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row(created_by=uuid4())), patch.object(
            project_routes,
            "get_project_requirements_detailed",
            return_value=requirements_payload,
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/requirements-detailed")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertIn("systems", payload)
        self.assertIn("profiles", payload["systems"][0])
