"""drop product.source_material_id legacy column

Revision ID: c1d2e3f4a5b6
Revises: ad4c8e1f7b20
Create Date: 2026-03-10 23:55:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "c1d2e3f4a5b6"
down_revision: Union[str, Sequence[str], None] = "ad4c8e1f7b20"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _column_exists(bind, table: str, column: str) -> bool:
    inspector = sa.inspect(bind)
    return any(col.get("name") == column for col in inspector.get_columns(table))


def _fk_name_for_column(bind, table: str, column: str) -> str | None:
    inspector = sa.inspect(bind)
    for fk in inspector.get_foreign_keys(table):
        if column in (fk.get("constrained_columns") or []):
            return fk.get("name")
    return None


def upgrade() -> None:
    bind = op.get_bind()
    if not _column_exists(bind, "product", "source_material_id"):
        return

    product = sa.table(
        "product",
        sa.column("source_type", sa.String(length=30)),
        sa.column("source_id", postgresql.UUID(as_uuid=True)),
        sa.column("source_material_id", postgresql.UUID(as_uuid=True)),
    )

    bind.execute(
        product.update()
        .where(product.c.source_material_id.isnot(None))
        .values(
            source_type="other_material",
            source_id=sa.case(
                (product.c.source_id.is_(None), product.c.source_material_id),
                else_=product.c.source_id,
            ),
        )
    )

    with op.batch_alter_table("product", schema=None) as batch:
        fk_name = _fk_name_for_column(bind, "product", "source_material_id")
        if fk_name:
            batch.drop_constraint(fk_name, type_="foreignkey")
        if _column_exists(bind, "product", "source_material_id"):
            batch.drop_column("source_material_id")


def downgrade() -> None:
    bind = op.get_bind()
    if _column_exists(bind, "product", "source_material_id"):
        return

    with op.batch_alter_table("product", schema=None) as batch:
        batch.add_column(sa.Column("source_material_id", postgresql.UUID(as_uuid=True), nullable=True))
        batch.create_foreign_key(
            "product_source_material_id_fkey",
            "other_material",
            ["source_material_id"],
            ["id"],
            ondelete="SET NULL",
        )

    product = sa.table(
        "product",
        sa.column("source_type", sa.String(length=30)),
        sa.column("source_id", postgresql.UUID(as_uuid=True)),
        sa.column("source_material_id", postgresql.UUID(as_uuid=True)),
    )

    bind.execute(
        product.update()
        .where(product.c.source_type == "other_material")
        .values(source_material_id=product.c.source_id)
    )
