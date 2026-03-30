"""Frozen contracts: faz-1.2 and faz-1.3 dealer contract helper normalization."""

from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.crud.project import _TemplateLookup, _validate_project_system_excluded_items
from app.crud.project_product import normalize_dealer_project_product_metadata
from app.schemas.project_product import DealerProductVariantOptionOut, DealerProjectProductMetadataIn


class DealerContractHelperTests(unittest.TestCase):
    def test_excluded_items_must_belong_to_template_universe(self) -> None:
        valid_template_id = uuid4()
        lookup = _TemplateLookup(
            by_template_id={valid_template_id: SimpleNamespace(id=valid_template_id)},
            by_source_id={},
        )

        _validate_project_system_excluded_items(
            excluded_items={str(valid_template_id)},
            template_lookups=(lookup, lookup, lookup, lookup),
        )

        with self.assertRaises(ValueError):
            _validate_project_system_excluded_items(
                excluded_items={str(uuid4())},
                template_lookups=(lookup, lookup, lookup, lookup),
            )

    def test_profile_variant_count_behavior_normalizes_to_internal_metadata(self) -> None:
        product = SimpleNamespace(
            product_type="component",
            source_type="profile",
            source_id=uuid4(),
        )
        metadata = DealerProjectProductMetadataIn(
            behavior="variant_count",
            variant_key="6000",
        )

        with patch(
            "app.crud.project_product._get_profile_source_or_raise",
            return_value=SimpleNamespace(birim_agirlik=Decimal("1.75")),
        ), patch(
            "app.crud.project_product.build_dealer_product_variant_options",
            return_value=[DealerProductVariantOptionOut(variant_key="6000", label="6000 mm")],
        ):
            normalized = normalize_dealer_project_product_metadata(
                None,
                product=product,
                quantity=Decimal("2"),
                metadata=metadata,
            )

        self.assertEqual(normalized["source_type"], "profile")
        self.assertEqual(Decimal(str(normalized["cut_length_mm"])), Decimal("6000"))
        self.assertEqual(Decimal(str(normalized["profile_unit_weight"])), Decimal("1.75"))
        self.assertEqual(normalized["behavior_snapshot"]["behavior"], "variant_count")
        self.assertEqual(normalized["behavior_snapshot"]["variant_key"], "6000")
        self.assertNotIn("total_weight_kg", normalized)

    def test_other_material_area_behavior_normalizes_to_internal_metadata(self) -> None:
        material_id = uuid4()
        product = SimpleNamespace(
            product_type="component",
            source_type="other_material",
            source_id=material_id,
        )
        metadata = DealerProjectProductMetadataIn(
            behavior="area",
            width_mm=Decimal("900"),
            height_mm=Decimal("2100"),
            count=2,
        )

        with patch(
            "app.services.dealer_product_contract._get_other_material_source_or_raise",
            return_value=SimpleNamespace(
                id=material_id,
                birim="M2",
                varyantli=False,
                satis_turu="olcu",
                optimizasyon_turu=None,
                hesaplama_turu=None,
            ),
        ), patch(
            "app.crud.project_product._get_other_material_source_or_raise",
            return_value=SimpleNamespace(
                id=material_id,
                birim="M2",
                varyantli=False,
                satis_turu="olcu",
                optimizasyon_turu=None,
                hesaplama_turu=None,
            ),
        ):
            normalized = normalize_dealer_project_product_metadata(
                None,
                product=product,
                quantity=Decimal("1"),
                metadata=metadata,
            )

        self.assertEqual(normalized["source_type"], "other_material")
        self.assertEqual(Decimal(str(normalized["width_mm"])), Decimal("900"))
        self.assertEqual(Decimal(str(normalized["height_mm"])), Decimal("2100"))
        self.assertEqual(normalized["count"], 2)
        self.assertEqual(normalized["behavior_snapshot"]["behavior"], "area")
        self.assertEqual(Decimal(str(normalized["behavior_snapshot"]["width_mm"])), Decimal("900"))
        self.assertEqual(Decimal(str(normalized["behavior_snapshot"]["height_mm"])), Decimal("2100"))
        self.assertEqual(Decimal(str(normalized["area_m2"])), Decimal("1.89"))


if __name__ == "__main__":
    unittest.main()
