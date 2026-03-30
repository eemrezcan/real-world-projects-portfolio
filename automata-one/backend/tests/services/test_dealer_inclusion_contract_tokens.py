from __future__ import annotations

import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from app.schemas.project import DealerInclusionConfigIn
from app.services import dealer_inclusion_contract


class DealerInclusionContractTokenTests(unittest.TestCase):
    def test_invalid_excluded_tokens_raise_contract_reason_code(self) -> None:
        payload = DealerInclusionConfigIn(
            preset="custom",
            excluded_items=["unknown_token"],
        )
        universe = dealer_inclusion_contract.DealerInclusionUniverse(
            groups_by_category={},
            token_to_template_id={},
            template_id_to_token={},
        )

        with patch.object(
            dealer_inclusion_contract,
            "build_dealer_inclusion_universe",
            return_value=universe,
        ):
            with self.assertRaises(HTTPException) as ctx:
                dealer_inclusion_contract.resolve_dealer_inclusion_config_for_write(
                    None,
                    system_variant_id=uuid4(),
                    inclusion_config=payload,
                )

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(
            ctx.exception.detail["error_code"],
            "LINEAGE_INVARIANT_VIOLATION",
        )
        self.assertEqual(
            ctx.exception.detail["details"]["reason_code"],
            "EXCLUDED_TOKEN_INVALID",
        )
        self.assertEqual(
            ctx.exception.detail["details"]["tokens"],
            ["unknown_token"],
        )


if __name__ == "__main__":
    unittest.main()
