"""cart domain rename phase1

Revision ID: d1e2f3a4b5c6
Revises: f2a3b4c5d6e7
Create Date: 2026-03-26 13:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "d1e2f3a4b5c6"
down_revision = "f2a3b4c5d6e7"
branch_labels = None
depends_on = None


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = :table_name
                LIMIT 1
                """
            ),
            {"table_name": table_name},
        ).scalar()
    )


def _column_exists(conn, table_name: str, column_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT 1
                FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = :table_name
                  AND column_name = :column_name
                LIMIT 1
                """
            ),
            {"table_name": table_name, "column_name": column_name},
        ).scalar()
    )


def _rename_table_if_needed(conn, old_name: str, new_name: str) -> None:
    if _table_exists(conn, old_name) and not _table_exists(conn, new_name):
        op.execute(sa.text(f'ALTER TABLE "{old_name}" RENAME TO "{new_name}"'))


def _rename_column_if_needed(conn, table_name: str, old_name: str, new_name: str) -> None:
    if _table_exists(conn, table_name) and _column_exists(conn, table_name, old_name) and not _column_exists(
        conn, table_name, new_name
    ):
        op.execute(sa.text(f'ALTER TABLE "{table_name}" RENAME COLUMN "{old_name}" TO "{new_name}"'))


def upgrade() -> None:
    conn = op.get_bind()

    # Table renames
    _rename_table_if_needed(conn, "project", "cart")
    _rename_table_if_needed(conn, "project_folder", "cart_folder")
    _rename_table_if_needed(conn, "project_product", "cart_product")
    _rename_table_if_needed(conn, "project_system", "cart_system")
    _rename_table_if_needed(conn, "project_system_profile", "cart_system_profile")
    _rename_table_if_needed(conn, "project_system_glass", "cart_system_glass")
    _rename_table_if_needed(conn, "project_system_material", "cart_system_material")
    _rename_table_if_needed(conn, "project_system_remote", "cart_system_remote")
    _rename_table_if_needed(conn, "project_computed_system", "cart_computed_system")

    _rename_table_if_needed(conn, "project_approval_audit_event", "cart_approval_audit_event")
    _rename_table_if_needed(conn, "project_approval_metric_counter", "cart_approval_metric_counter")
    _rename_table_if_needed(conn, "project_approval_runtime", "cart_approval_runtime")
    _rename_table_if_needed(conn, "project_optimization", "cart_optimization")
    _rename_table_if_needed(conn, "project_code_ledger", "cart_code_ledger")
    _rename_table_if_needed(conn, "project_code_rule", "cart_code_rule")
    _rename_table_if_needed(conn, "project_pricing_snapshot", "cart_pricing_snapshot")
    _rename_table_if_needed(conn, "project_price_sync_retry_cooldown", "cart_price_sync_retry_cooldown")
    _rename_table_if_needed(conn, "project_profile_deduction", "cart_profile_deduction")
    _rename_table_if_needed(conn, "project_variant_profile_allowed_length", "cart_variant_profile_allowed_length")
    _rename_table_if_needed(
        conn, "project_variant_profile_allowed_length_setting", "cart_variant_profile_allowed_length_setting"
    )
    _rename_table_if_needed(conn, "project_inventory_tx", "cart_inventory_tx")

    # Core cart table columns
    _rename_column_if_needed(conn, "cart", "project_kodu", "cart_code")
    _rename_column_if_needed(conn, "cart", "project_name", "cart_name")
    if _table_exists(conn, "cart") and not _column_exists(conn, "cart", "cart_status"):
        op.add_column("cart", sa.Column("cart_status", sa.String(length=20), nullable=False, server_default="open"))
        if _column_exists(conn, "cart", "is_teklif"):
            op.execute(
                sa.text(
                    """
                    UPDATE cart
                    SET cart_status = CASE
                        WHEN COALESCE(is_teklif, TRUE) THEN 'open'
                        ELSE 'approved'
                    END
                    """
                )
            )
            op.drop_column("cart", "is_teklif")

    # FK column renames used by updated models
    _rename_column_if_needed(conn, "order", "project_id", "cart_id")
    _rename_column_if_needed(conn, "cart_computed_system", "project_id", "cart_id")
    _rename_column_if_needed(conn, "cart_system", "project_id", "cart_id")
    _rename_column_if_needed(conn, "cart_product", "project_id", "cart_id")
    _rename_column_if_needed(conn, "cart_inventory_tx", "project_id", "cart_id")
    _rename_column_if_needed(conn, "inventory_movement", "project_id", "cart_id")
    _rename_column_if_needed(conn, "inventory_audit_snapshot", "project_id", "cart_id")
    _rename_column_if_needed(conn, "cart_system_profile", "project_system_id", "cart_system_id")
    _rename_column_if_needed(conn, "cart_system_glass", "project_system_id", "cart_system_id")
    _rename_column_if_needed(conn, "cart_system_material", "project_system_id", "cart_system_id")
    _rename_column_if_needed(conn, "cart_system_remote", "project_system_id", "cart_system_id")

    # cart_system shape support (subchild-based)
    if _table_exists(conn, "cart_system") and not _column_exists(conn, "cart_system", "subchild_id"):
        op.add_column("cart_system", sa.Column("subchild_id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=True))
    if _table_exists(conn, "cart_system") and not _column_exists(conn, "cart_system", "sort_index"):
        op.add_column("cart_system", sa.Column("sort_index", sa.Integer(), nullable=False, server_default="0"))

    if _table_exists(conn, "cart_system"):
        for col in ("system_variant_id", "lineage_node_id", "width_mm", "height_mm", "quantity"):
            if _column_exists(conn, "cart_system", col):
                op.execute(sa.text(f'ALTER TABLE "cart_system" ALTER COLUMN "{col}" DROP NOT NULL'))


def downgrade() -> None:
    # One-way migration for now; legacy naming rollback is intentionally omitted.
    pass
