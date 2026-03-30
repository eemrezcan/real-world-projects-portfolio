"""cart column rename phase2

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
Create Date: 2026-03-26 17:45:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "f4a5b6c7d8e9"
down_revision = "e3f4a5b6c7d8"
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


def _rename_column_if_needed(conn, table_name: str, old_name: str, new_name: str) -> None:
    if _table_exists(conn, table_name) and _column_exists(conn, table_name, old_name) and not _column_exists(
        conn, table_name, new_name
    ):
        op.execute(sa.text(f'ALTER TABLE "{table_name}" RENAME COLUMN "{old_name}" TO "{new_name}"'))


def upgrade() -> None:
    conn = op.get_bind()

    rename_pairs = [
        ("cart", "use_project_override", "use_cart_override"),
        ("cart_approval_audit_event", "project_id", "cart_id"),
        ("cart_approval_runtime", "project_id", "cart_id"),
        ("cart_approval_metric_counter", "last_project_id", "last_cart_id"),
        ("cart_code_ledger", "project_id", "cart_id"),
        ("cart_code_ledger", "project_kodu", "cart_code"),
        ("cart_optimization", "project_id", "cart_id"),
        ("cart_price_sync_retry_cooldown", "project_id", "cart_id"),
        ("cart_profile_deduction", "project_id", "cart_id"),
        ("cart_variant_profile_allowed_length", "project_id", "cart_id"),
        ("cart_variant_profile_allowed_length_setting", "project_id", "cart_id"),
        ("order_pricing_snapshot", "project_id", "cart_id"),
        ("bulk_optimization", "project_ids", "cart_ids"),
        ("bulk_optimization", "project_content_pins", "cart_content_pins"),
        ("cart_system_profile", "is_project_active", "is_cart_active"),
        ("cart_system_glass", "is_project_active", "is_cart_active"),
        ("cart_system_material", "is_project_active", "is_cart_active"),
        ("cart_system_remote", "is_project_active", "is_cart_active"),
        ("system_lineage_node", "project_scope_id", "cart_scope_id"),
    ]

    for table_name, old_name, new_name in rename_pairs:
        _rename_column_if_needed(conn, table_name, old_name, new_name)


def downgrade() -> None:
    conn = op.get_bind()

    rename_pairs = [
        ("cart", "use_cart_override", "use_project_override"),
        ("cart_approval_audit_event", "cart_id", "project_id"),
        ("cart_approval_runtime", "cart_id", "project_id"),
        ("cart_approval_metric_counter", "last_cart_id", "last_project_id"),
        ("cart_code_ledger", "cart_id", "project_id"),
        ("cart_code_ledger", "cart_code", "project_kodu"),
        ("cart_optimization", "cart_id", "project_id"),
        ("cart_price_sync_retry_cooldown", "cart_id", "project_id"),
        ("cart_profile_deduction", "cart_id", "project_id"),
        ("cart_variant_profile_allowed_length", "cart_id", "project_id"),
        ("cart_variant_profile_allowed_length_setting", "cart_id", "project_id"),
        ("order_pricing_snapshot", "cart_id", "project_id"),
        ("bulk_optimization", "cart_ids", "project_ids"),
        ("bulk_optimization", "cart_content_pins", "project_content_pins"),
        ("cart_system_profile", "is_cart_active", "is_project_active"),
        ("cart_system_glass", "is_cart_active", "is_project_active"),
        ("cart_system_material", "is_cart_active", "is_project_active"),
        ("cart_system_remote", "is_cart_active", "is_project_active"),
        ("system_lineage_node", "cart_scope_id", "project_scope_id"),
    ]

    for table_name, old_name, new_name in rename_pairs:
        _rename_column_if_needed(conn, table_name, old_name, new_name)
