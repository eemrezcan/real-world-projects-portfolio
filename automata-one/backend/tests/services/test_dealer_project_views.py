"""Frozen contracts: faz-1.4 dealer project view projection."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import main  # noqa: F401

from app.crud.project_product import serialize_dealer_project_product
from app.schemas.project import (
    DealerInclusionConfigOut,
    DealerInclusionSelectableItemOut,
    DealerSystemInclusionOptionsOut,
    DealerSystemInclusionSelectableItemsOut,
    DealerSystemPriceSummaryOut,
)
from app.services.project_view import _build_dealer_system_summary


class DealerProjectViewTests(unittest.TestCase):
    def test_dealer_product_serializer_hides_technical_fields(self) -> None:
        product = SimpleNamespace(
            product_type="component",
            source_type="glass_type",
            source_id=uuid4(),
            unit="m2",
            pricing_type="olculu",
            name="Cam Panel",
            photo_url="/media/panel.png",
        )
        row = SimpleNamespace(
            id=uuid4(),
            project_id=uuid4(),
            product_id=uuid4(),
            product_variant_id=None,
            product=product,
            product_variant=None,
            quantity=Decimal("2"),
            unit_price=Decimal("125.50"),
            price_currency="TRY",
            note="note",
            component_metadata={
                "width_mm": 900,
                "height_mm": 2100,
                "count": 2,
                "source_type": "glass_type",
            },
            is_active=True,
            order_index=0,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
            product_name_snapshot=None,
            variant_label_snapshot=None,
            product_photo_url_snapshot=None,
            pricing_type_snapshot=None,
            unit_snapshot=None,
        )

        with patch(
            "app.crud.project_product.build_dealer_product_form_defaults",
            return_value={"quantity": 1, "count": 1},
        ):
            serialized = serialize_dealer_project_product(SimpleNamespace(), row)
        payload = serialized.dict(exclude_none=True)

        self.assertNotIn("source_type", payload)
        self.assertNotIn("source_id", payload)
        self.assertEqual(payload["behavior"], "area")
        self.assertEqual(payload["display_unit"], "m2")
        self.assertIn("metadata", payload)
        self.assertEqual(payload["metadata"]["behavior"], "area")
        self.assertEqual(payload["metadata"]["width_mm"], Decimal("900"))
        self.assertEqual(payload["metadata"]["height_mm"], Decimal("2100"))
        self.assertEqual(payload["metadata"]["count"], 2)

    def test_dealer_system_summary_hides_technical_children(self) -> None:
        system_row = SimpleNamespace(
            project_system_id=uuid4(),
            system_variant_id=uuid4(),
            system=SimpleNamespace(name="Sürme Seri"),
            name="Variant A",
            width_mm=1500,
            height_mm=2200,
            quantity=1,
            variable_values={"kanat": 2.0},
            inclusion_config={"preset": "full", "categories": {"profiles": True, "glass": True, "materials": True, "remotes": True}, "excluded_items": []},
            profiles=[
                SimpleNamespace(is_project_active=True),
                SimpleNamespace(is_project_active=False),
            ],
            glasses=[SimpleNamespace(is_project_active=True)],
            materials=[SimpleNamespace(is_project_active=True)],
            remotes=[],
            stok_guncel=True,
        )

        summary = _build_dealer_system_summary(
            system_row,
            db=None,
            price_summary=DealerSystemPriceSummaryOut(currency="TRY", line_total=Decimal("450.00")),
            price_stale=False,
            pricing_is_stale=True,
        )
        payload = summary.dict()

        self.assertIn("labels", payload)
        self.assertIn("inclusion_options", payload)
        self.assertIn("composition_summary", payload)
        self.assertIn("price_summary", payload)
        self.assertIn("readiness_flags", payload)
        self.assertNotIn("profiles", payload)
        self.assertNotIn("glasses", payload)
        self.assertIn("profiles", payload["inclusion_options"]["selectable_items"])
        self.assertEqual(
            payload["inclusion_options"]["selectable_items"]["profiles"][0]["label"],
            "Profil",
        )
        self.assertEqual(payload["composition_summary"]["profiles_total"], 2)
        self.assertEqual(payload["composition_summary"]["profiles_active"], 1)
        self.assertEqual(payload["readiness_flags"]["pricing_is_stale"], True)

    def test_dealer_system_summary_uses_tokenized_inclusion_projection_when_db_available(self) -> None:
        system_row = SimpleNamespace(
            id=uuid4(),
            system_variant_id=uuid4(),
            width_mm=1500,
            height_mm=2200,
            quantity=1,
            variable_values={},
            inclusion_config={"preset": "custom"},
            profiles=[],
            glasses=[],
            materials=[],
            remotes=[],
            updated_at=datetime.now(timezone.utc),
        )

        with patch(
            "app.services.project_view.dealer_inclusion_contract.build_dealer_inclusion_config_out",
            return_value=DealerInclusionConfigOut(
                preset="custom",
                categories={"profiles": True, "glass": True, "materials": True, "remotes": True},
                excluded_items=["inc_token_1"],
            ),
        ), patch(
            "app.services.project_view.dealer_inclusion_contract.build_dealer_inclusion_options_out",
            return_value=DealerSystemInclusionOptionsOut(
                selectable_items=DealerSystemInclusionSelectableItemsOut(
                    profiles=[
                        DealerInclusionSelectableItemOut(
                            label="Kasa Profili",
                            total_count=2,
                            included_count=1,
                            selection_tokens=["inc_token_1", "inc_token_2"],
                            excluded_tokens=["inc_token_1"],
                        )
                    ]
                )
            ),
        ):
            summary = _build_dealer_system_summary(
                system_row,
                db=SimpleNamespace(),
                system_name="Sürme Seri",
                variant_name="Variant A",
                price_summary=DealerSystemPriceSummaryOut(currency="TRY", line_total=Decimal("450.00")),
                price_stale=False,
                pricing_is_stale=False,
                stock_synced_at=datetime.now(timezone.utc),
            )

        payload = summary.dict()
        self.assertEqual(payload["inclusion_config"]["excluded_items"], ["inc_token_1"])
        self.assertEqual(
            payload["inclusion_options"]["selectable_items"]["profiles"][0]["selection_tokens"],
            ["inc_token_1", "inc_token_2"],
        )
        self.assertEqual(
            payload["inclusion_options"]["selectable_items"]["profiles"][0]["excluded_tokens"],
            ["inc_token_1"],
        )


if __name__ == "__main__":
    unittest.main()
