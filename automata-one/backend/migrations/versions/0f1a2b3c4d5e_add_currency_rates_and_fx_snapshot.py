"""add currency rates and fx snapshot columns

Revision ID: 0f1a2b3c4d5e
Revises: f6a7b8c9d0e1
Create Date: 2026-03-06 00:00:00.000000
"""

from alembic import op
import sqlalchemy as sa
from uuid import uuid4


# revision identifiers, used by Alembic.
revision = "0f1a2b3c4d5e"
down_revision = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


SNAPSHOT_TABLES = [
    "project_system_profile",
    "project_system_glass",
    "project_system_material",
    "project_system_remote",
    "project_extra_profile",
    "project_extra_glass",
    "project_extra_material",
    "project_extra_remote",
]


def _add_fx_columns(table_name: str) -> None:
    op.add_column(table_name, sa.Column("price_currency", sa.String(length=5), nullable=True))
    op.add_column(table_name, sa.Column("fx_rate_to_try", sa.Numeric(18, 8), nullable=True))


def _drop_fx_columns(table_name: str) -> None:
    op.drop_column(table_name, "fx_rate_to_try")
    op.drop_column(table_name, "price_currency")


def upgrade() -> None:
    op.create_table(
        "currency_rate",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("base_currency", sa.String(length=5), nullable=False),
        sa.Column("quote_currency", sa.String(length=5), nullable=False),
        sa.Column("rate", sa.Numeric(18, 8), nullable=False),
        sa.Column("source", sa.String(length=50), nullable=False, server_default="manual"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("fetched_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("rate > 0", name="ck_currency_rate_positive"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("base_currency", "quote_currency", name="uq_currency_rate_pair"),
    )
    op.create_index(
        "ix_currency_rate_pair_active",
        "currency_rate",
        ["base_currency", "quote_currency", "is_active"],
    )

    for table_name in SNAPSHOT_TABLES:
        _add_fx_columns(table_name)
        op.execute(
            sa.text(
                f"""
                UPDATE {table_name}
                SET price_currency = 'TRY',
                    fx_rate_to_try = 1
                WHERE unit_price IS NOT NULL
                  AND price_currency IS NULL
                """
            )
        )

    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            INSERT INTO currency_rate (id, base_currency, quote_currency, rate, source, is_active)
            VALUES (:id, 'TRY', 'TRY', 1, 'system', true)
            ON CONFLICT (base_currency, quote_currency) DO NOTHING
            """
        ),
        {"id": str(uuid4())},
    )


def downgrade() -> None:
    for table_name in reversed(SNAPSHOT_TABLES):
        _drop_fx_columns(table_name)

    op.drop_index("ix_currency_rate_pair_active", table_name="currency_rate")
    op.drop_table("currency_rate")
