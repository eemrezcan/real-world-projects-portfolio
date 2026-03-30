"""add project stock sync columns and updated_at columns for requirement rows

Revision ID: ab3d8e5f0c12
Revises: 2f4d8a7c1b39
Create Date: 2026-03-03 17:05:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "ab3d8e5f0c12"
down_revision: Union[str, Sequence[str], None] = "2f4d8a7c1b39"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_fk(inspector: sa.Inspector, table_name: str, constrained_columns: list[str]) -> bool:
    wanted = tuple(constrained_columns)
    for fk in inspector.get_foreign_keys(table_name):
        cols = tuple(fk.get("constrained_columns") or [])
        if cols == wanted:
            return True
    return False


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "project", "stock_last_synced_at"):
        op.add_column("project", sa.Column("stock_last_synced_at", sa.TIMESTAMP(timezone=True), nullable=True))
    if not _has_column(inspector, "project", "stock_last_sync_batch_id"):
        op.add_column("project", sa.Column("stock_last_sync_batch_id", postgresql.UUID(as_uuid=True), nullable=True))
    if not _has_column(inspector, "project", "stock_last_sync_by"):
        op.add_column("project", sa.Column("stock_last_sync_by", postgresql.UUID(as_uuid=True), nullable=True))

    inspector = sa.inspect(bind)
    if _has_column(inspector, "project", "stock_last_sync_by") and not _has_fk(
        inspector, "project", ["stock_last_sync_by"]
    ):
        op.create_foreign_key(
            "fk_project_stock_last_sync_by_app_user",
            "project",
            "app_user",
            ["stock_last_sync_by"],
            ["id"],
            ondelete="SET NULL",
        )

    tables_needing_updated_at = [
        "project_system",
        "project_system_profile",
        "project_system_glass",
        "project_system_material",
        "project_system_remote",
        "project_extra_material",
        "project_extra_profile",
        "project_extra_glass",
        "project_extra_remote",
    ]

    inspector = sa.inspect(bind)
    for table_name in tables_needing_updated_at:
        if not _has_column(inspector, table_name, "updated_at"):
            op.add_column(
                table_name,
                sa.Column(
                    "updated_at",
                    sa.TIMESTAMP(timezone=True),
                    nullable=False,
                    server_default=sa.text("now()"),
                ),
            )
            inspector = sa.inspect(bind)


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    tables_needing_updated_at = [
        "project_extra_remote",
        "project_extra_glass",
        "project_extra_profile",
        "project_extra_material",
        "project_system_remote",
        "project_system_material",
        "project_system_glass",
        "project_system_profile",
        "project_system",
    ]
    for table_name in tables_needing_updated_at:
        if _has_column(inspector, table_name, "updated_at"):
            op.drop_column(table_name, "updated_at")
            inspector = sa.inspect(bind)

    if _has_column(inspector, "project", "stock_last_sync_by"):
        for fk in inspector.get_foreign_keys("project"):
            cols = tuple(fk.get("constrained_columns") or [])
            if cols == ("stock_last_sync_by",):
                if fk.get("name"):
                    op.drop_constraint(fk["name"], "project", type_="foreignkey")
                break

    inspector = sa.inspect(bind)
    if _has_column(inspector, "project", "stock_last_sync_by"):
        op.drop_column("project", "stock_last_sync_by")
    if _has_column(inspector, "project", "stock_last_sync_batch_id"):
        op.drop_column("project", "stock_last_sync_batch_id")
    if _has_column(inspector, "project", "stock_last_synced_at"):
        op.drop_column("project", "stock_last_synced_at")
