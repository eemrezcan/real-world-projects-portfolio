from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.crud import project_product as project_product_crud
from app.schemas.project_product import DealerProjectProductMetadataOut, ProjectProductUpdate
from app.services.dealer_product_contract import DealerProductContract


class ProjectProductSameSourceTests(TestCase):
    def test_sync_lineage_projection_sets_inherited_group_and_provenance(self) -> None:
        db = Mock()
        project_id = uuid4()
        source_id = uuid4()
        provenance_lineage_node_id = uuid4()
        product = SimpleNamespace(source_type="remote", source_id=source_id)
        row = SimpleNamespace(
            project_id=project_id,
            same_source_group_id=None,
            inherited_source_lock_reason=None,
            provenance_lineage_node_id=None,
        )
        query = Mock()
        query.join.return_value = query
        query.filter.return_value = query
        query.all.return_value = [
            (
                "grp:inherited:tpl-22",
                provenance_lineage_node_id,
                provenance_lineage_node_id,
                "inherited",
            )
        ]
        db.query.return_value = query

        changed = project_product_crud.sync_project_product_lineage_projection_row(
            db,
            row=row,
            product=product,
        )

        self.assertTrue(changed)
        self.assertEqual(row.same_source_group_id, "grp:inherited:tpl-22")
        self.assertEqual(row.inherited_source_lock_reason, "template_inherited")
        self.assertEqual(row.provenance_lineage_node_id, provenance_lineage_node_id)

    def test_sync_lineage_projection_can_preserve_existing_locked_fields_when_unresolved(self) -> None:
        db = Mock()
        source_id = uuid4()
        row = SimpleNamespace(
            project_id=uuid4(),
            same_source_group_id="grp:inherited:tpl-22",
            inherited_source_lock_reason="template_inherited",
            provenance_lineage_node_id=uuid4(),
        )
        product = SimpleNamespace(source_type="remote", source_id=source_id)
        query = Mock()
        query.join.return_value = query
        query.filter.return_value = query
        query.all.return_value = []
        db.query.return_value = query

        changed = project_product_crud.sync_project_product_lineage_projection_row(
            db,
            row=row,
            product=product,
            preserve_existing_when_unresolved=True,
        )

        self.assertFalse(changed)
        self.assertEqual(row.same_source_group_id, "grp:inherited:tpl-22")
        self.assertEqual(row.inherited_source_lock_reason, "template_inherited")

    def test_update_rejects_inherited_same_source_group(self) -> None:
        db = Mock()
        project_id = uuid4()
        row = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            same_source_group_id="grp:inherited:tpl-22",
            inherited_source_lock_reason="template_inherited",
            provenance_lineage_node_id=uuid4(),
        )

        with patch.object(
            project_product_crud,
            "_get_project_or_raise",
            return_value=SimpleNamespace(id=project_id, is_teklif=True),
        ), patch.object(
            project_product_crud,
            "_get_project_product_row",
            return_value=row,
        ), self.assertRaises(HTTPException) as ctx:
            project_product_crud.update_project_product(
                db,
                project_id,
                row.id,
                ProjectProductUpdate(quantity=Decimal("2")),
            )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "SAME_SOURCE_GROUP_LOCKED")
        self.assertEqual(
            ctx.exception.detail["details"]["same_source_group_id"],
            "grp:inherited:tpl-22",
        )

    def test_serializers_surface_same_source_projection_fields(self) -> None:
        provenance_lineage_node_id = uuid4()
        product = SimpleNamespace(
            product_type="component",
            source_type="remote",
            source_id=uuid4(),
            unit="adet",
            pricing_type="adetli",
            name="Kilitleme Modulu",
            photo_url="/media/module.png",
        )
        row = SimpleNamespace(
            id=uuid4(),
            project_id=uuid4(),
            product_id=uuid4(),
            product_variant_id=None,
            product=product,
            product_variant=None,
            project=None,
            quantity=Decimal("2"),
            unit_price=Decimal("15"),
            price_currency="TRY",
            note="locked row",
            component_metadata=None,
            migrated_from_type=None,
            migrated_from_id=None,
            same_source_group_id="grp:inherited:tpl-22",
            inherited_source_lock_reason="template_inherited",
            provenance_lineage_node_id=provenance_lineage_node_id,
            is_active=True,
            order_index=0,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
            product_name_snapshot=None,
            variant_label_snapshot=None,
            product_photo_url_snapshot=None,
            pricing_type_snapshot=None,
            unit_snapshot=None,
            inventory_item_id_snapshot=None,
            inventory_item_type_snapshot=None,
            inventory_variant_key_snapshot=None,
            qty_base_snapshot=None,
        )

        with patch.object(
            project_product_crud,
            "resolve_project_product_pricing_basis",
            return_value=(Decimal("2"), "adet", "quantity"),
        ):
            serialized = project_product_crud.serialize_project_product(row)

        self.assertEqual(serialized.same_source_group_id, "grp:inherited:tpl-22")
        self.assertEqual(serialized.source_kind, "inherited")
        self.assertEqual(serialized.inherited_source_lock_reason, "template_inherited")
        self.assertEqual(serialized.provenance_lineage_node_id, provenance_lineage_node_id)

        with patch(
            "app.services.dealer_product_contract.build_dealer_product_contract",
            return_value=DealerProductContract(
                behavior="count",
                variant_options=[],
                display_unit="adet",
                form_defaults={"quantity": 1},
            ),
        ), patch(
            "app.services.dealer_product_contract.build_dealer_project_product_metadata_out",
            return_value=DealerProjectProductMetadataOut(behavior="count"),
        ), patch(
            "app.services.dealer_product_contract.resolve_project_product_pricing_quantity",
            return_value=(Decimal("2"), "adet", "quantity"),
        ):
            dealer_serialized = project_product_crud.serialize_dealer_project_product(SimpleNamespace(), row)

        self.assertEqual(dealer_serialized.same_source_group_id, "grp:inherited:tpl-22")
        self.assertEqual(dealer_serialized.source_kind, "inherited")
        self.assertEqual(dealer_serialized.inherited_source_lock_reason, "template_inherited")
        self.assertEqual(dealer_serialized.provenance_lineage_node_id, provenance_lineage_node_id)
