"""Frozen contracts: faz-1.1 to faz-1.3 dealer payload schema guards."""

from __future__ import annotations

import unittest
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.project import (
    DealerProjectSystemInclusionUpdateIn,
    DealerProjectSystemRequirementIn,
    ProjectSystemInclusionUpdateIn,
)
from app.schemas.project_product import DealerProjectProductAdd


class DealerProjectPayloadSchemaTests(unittest.TestCase):
    def test_dealer_system_payload_rejects_technical_child_rows(self) -> None:
        payload = {
            "systems": [
                {
                    "system_variant_id": str(uuid4()),
                    "width_mm": 1200,
                    "height_mm": 1400,
                    "quantity": 2,
                    "profiles": [
                        {
                            "profile_id": str(uuid4()),
                            "cut_length_mm": 1200,
                            "cut_count": 2,
                            "total_weight_kg": 12.5,
                        }
                    ],
                }
            ]
        }

        with self.assertRaises(ValidationError):
            DealerProjectSystemRequirementIn.parse_obj(payload)

    def test_dealer_product_payload_rejects_technical_metadata_fields(self) -> None:
        payload = {
            "product_id": str(uuid4()),
            "quantity": 1,
            "metadata": {
                "behavior": "length",
                "cut_length_mm": 6000,
            },
        }

        with self.assertRaises(ValidationError):
            DealerProjectProductAdd.parse_obj(payload)

    def test_dealer_inclusion_payload_rejects_extra_root_fields(self) -> None:
        with self.assertRaises(ValidationError):
            ProjectSystemInclusionUpdateIn.parse_obj(
                {
                    "inclusion_config": {"preset": "full"},
                    "profiles": [],
                }
            )

    def test_dealer_product_payload_requires_variant_key_for_variant_count(self) -> None:
        payload = {
            "product_id": str(uuid4()),
            "quantity": 3,
            "metadata": {
                "behavior": "variant_count",
            },
        }

        with self.assertRaises(ValidationError):
            DealerProjectProductAdd.parse_obj(payload)

    def test_dealer_product_payload_accepts_area_behavior(self) -> None:
        payload = {
            "product_id": str(uuid4()),
            "quantity": 3,
            "metadata": {
                "behavior": "area",
                "width_mm": 900,
                "height_mm": 2100,
                "count": 2,
            },
        }

        parsed = DealerProjectProductAdd.parse_obj(payload)

        self.assertEqual(parsed.quantity, 3)
        self.assertIsNotNone(parsed.metadata)
        self.assertEqual(parsed.metadata.behavior, "area")
        self.assertEqual(parsed.metadata.width_mm, 900)
        self.assertEqual(parsed.metadata.height_mm, 2100)
        self.assertEqual(parsed.metadata.count, 2)

    def test_dealer_inclusion_payload_accepts_selection_tokens(self) -> None:
        parsed = DealerProjectSystemInclusionUpdateIn.parse_obj(
            {
                "inclusion_config": {
                    "preset": "custom",
                    "excluded_items": ["inc_token_1", "inc_token_2"],
                }
            }
        )

        self.assertEqual(parsed.inclusion_config.excluded_items, ["inc_token_1", "inc_token_2"])
        self.assertEqual(parsed.inclusion_config.preset, "custom")


if __name__ == "__main__":
    unittest.main()
