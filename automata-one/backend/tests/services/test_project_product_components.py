from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from app.services.project_product_components import (
    build_project_product_metadata_view,
    resolve_project_product_pricing_quantity,
)


class ProjectProductComponentMetadataTests(unittest.TestCase):
    def test_legacy_profile_metadata_builds_behavior_snapshot(self) -> None:
        product = SimpleNamespace(
            product_type="component",
            source_type="profile",
            source_id=uuid4(),
        )

        normalized = build_project_product_metadata_view(
            {
                "source_type": "profile",
                "cut_length_mm": Decimal("6000"),
                "profile_unit_weight": Decimal("1.75"),
            },
            product=product,
        )

        self.assertIsNotNone(normalized)
        assert normalized is not None
        self.assertEqual(normalized["behavior_snapshot"]["behavior"], "variant_count")
        self.assertEqual(normalized["behavior_snapshot"]["variant_key"], "6000")
        self.assertEqual(Decimal(str(normalized["cut_length_mm"])), Decimal("6000"))

    def test_pricing_quantity_accepts_behavior_snapshot_only_payload(self) -> None:
        product = SimpleNamespace(
            product_type="component",
            source_type="other_material",
            source_id=uuid4(),
            unit="adet",
        )

        qty, qty_uom, formula = resolve_project_product_pricing_quantity(
            product=product,
            quantity=Decimal("2"),
            metadata={
                "source_type": "other_material",
                "behavior_snapshot": {
                    "behavior": "area",
                    "width_mm": Decimal("900"),
                    "height_mm": Decimal("2100"),
                    "count": 2,
                },
            },
        )

        self.assertEqual(qty_uom, "m2")
        self.assertEqual(formula, "other_material_area_m2 * unit_price_try")
        self.assertEqual(qty, Decimal("7.56"))


if __name__ == "__main__":
    unittest.main()
