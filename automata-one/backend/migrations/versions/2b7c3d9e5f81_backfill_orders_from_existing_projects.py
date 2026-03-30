"""backfill orders from existing approved projects

Revision ID: 2b7c3d9e5f81
Revises: 1a9f2d6c4b70
Create Date: 2026-03-05 00:10:00.000000

"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy import and_
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2b7c3d9e5f81"
down_revision: Union[str, Sequence[str], None] = "1a9f2d6c4b70"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _build_legacy_base(project_code: str | None) -> str:
    raw = f"LEGACY-{(project_code or 'NO_CODE').strip() or 'NO_CODE'}"
    return raw[:50]


def _with_suffix(base: str, suffix_number: int) -> str:
    suffix = f"-{suffix_number}"
    keep_len = max(1, 50 - len(suffix))
    return f"{base[:keep_len]}{suffix}"


def _next_unique_legacy_code(existing_codes: set[str], project_code: str | None) -> str:
    base = _build_legacy_base(project_code)
    candidate = base
    seq = 2
    while candidate in existing_codes:
        candidate = _with_suffix(base, seq)
        seq += 1
    existing_codes.add(candidate)
    return candidate


def backfill_orders(conn) -> int:
    project = sa.table(
        "project",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("project_kodu", sa.String()),
        sa.column("customer_id", postgresql.UUID(as_uuid=True)),
        sa.column("created_by", postgresql.UUID(as_uuid=True)),
        sa.column("is_teklif", sa.Boolean()),
        sa.column("approval_date", sa.TIMESTAMP(timezone=True)),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
    )
    order = sa.table(
        "order",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("order_code", sa.String()),
        sa.column("project_id", postgresql.UUID(as_uuid=True)),
        sa.column("tenant_id", postgresql.UUID(as_uuid=True)),
        sa.column("customer_id", postgresql.UUID(as_uuid=True)),
        sa.column("status", sa.String()),
        sa.column("priority", sa.String()),
        sa.column("due_date", sa.TIMESTAMP(timezone=True)),
        sa.column("approval_date", sa.TIMESTAMP(timezone=True)),
        sa.column("cancellation_date", sa.TIMESTAMP(timezone=True)),
        sa.column("cancellation_reason", sa.Text()),
        sa.column("pricing_snapshot_id", postgresql.UUID(as_uuid=True)),
        sa.column("subtotal", sa.Numeric(12, 2)),
        sa.column("discount_total", sa.Numeric(12, 2)),
        sa.column("tax_rate", sa.Numeric(5, 4)),
        sa.column("tax_amount", sa.Numeric(12, 2)),
        sa.column("grand_total", sa.Numeric(12, 2)),
        sa.column("payment_status", sa.String()),
        sa.column("total_paid", sa.Numeric(12, 2)),
        sa.column("remaining_balance", sa.Numeric(12, 2)),
        sa.column("payment_due_date", sa.TIMESTAMP(timezone=True)),
        sa.column("production_progress", sa.Numeric(5, 2)),
        sa.column("notes", sa.Text()),
        sa.column("current_version", sa.Integer()),
        sa.column("created_by", postgresql.UUID(as_uuid=True)),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
        sa.column("updated_at", sa.TIMESTAMP(timezone=True)),
    )
    snapshot = sa.table(
        "project_pricing_snapshot",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("project_id", postgresql.UUID(as_uuid=True)),
        sa.column("totals", postgresql.JSONB(astext_type=sa.Text())),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
    )
    history = sa.table(
        "order_history",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("order_id", postgresql.UUID(as_uuid=True)),
        sa.column("action", sa.String()),
        sa.column("old_value", sa.String()),
        sa.column("new_value", sa.String()),
        sa.column("details", postgresql.JSONB(astext_type=sa.Text())),
        sa.column("performed_by", postgresql.UUID(as_uuid=True)),
        sa.column("performed_at", sa.TIMESTAMP(timezone=True)),
    )

    rows = conn.execute(
        sa.select(
            project.c.id,
            project.c.project_kodu,
            project.c.customer_id,
            project.c.created_by,
            project.c.approval_date,
            project.c.created_at,
        )
        .select_from(project.outerjoin(order, order.c.project_id == project.c.id))
        .where(and_(project.c.is_teklif == sa.false(), order.c.id.is_(None)))
        .order_by(project.c.created_by.asc(), project.c.created_at.asc(), project.c.id.asc())
    ).mappings().all()

    existing_order_codes = conn.execute(sa.select(order.c.tenant_id, order.c.order_code)).mappings().all()
    tenant_code_sets: dict[object, set[str]] = {}
    for row in existing_order_codes:
        tenant_code_sets.setdefault(row["tenant_id"], set()).add(str(row["order_code"]))

    inserted = 0
    for row in rows:
        tenant_id = row["created_by"]
        tenant_code_sets.setdefault(tenant_id, set())

        latest_snapshot = conn.execute(
            sa.select(snapshot.c.id, snapshot.c.totals)
            .where(snapshot.c.project_id == row["id"])
            .order_by(snapshot.c.created_at.desc(), snapshot.c.id.desc())
            .limit(1)
        ).mappings().first()

        totals = (latest_snapshot["totals"] if latest_snapshot is not None else None) or {}
        subtotal = _to_decimal(totals.get("subtotal", totals.get("toplam")), "0")
        tax_amount = _to_decimal(totals.get("tax_amount", totals.get("kdv")), "0")
        grand_total = _to_decimal(totals.get("grand_total", totals.get("genelToplam")), "0")
        if subtotal > 0:
            tax_rate = (tax_amount / subtotal).quantize(Decimal("0.0001"))
        else:
            tax_rate = Decimal("0.20")

        order_id = uuid4()
        order_code = _next_unique_legacy_code(tenant_code_sets[tenant_id], row["project_kodu"])

        conn.execute(
            order.insert().values(
                id=order_id,
                order_code=order_code,
                project_id=row["id"],
                tenant_id=tenant_id,
                customer_id=row["customer_id"],
                status="delivered",
                priority="normal",
                due_date=None,
                approval_date=row["approval_date"],
                cancellation_date=None,
                cancellation_reason=None,
                pricing_snapshot_id=(latest_snapshot["id"] if latest_snapshot is not None else None),
                subtotal=subtotal,
                discount_total=Decimal("0"),
                tax_rate=tax_rate,
                tax_amount=tax_amount,
                grand_total=grand_total,
                payment_status="unpaid",
                total_paid=Decimal("0"),
                remaining_balance=grand_total,
                payment_due_date=None,
                production_progress=Decimal("100.00"),
                notes="Legacy backfill order",
                current_version=1,
                created_by=row["created_by"],
                created_at=(row["created_at"] or datetime.now(timezone.utc)),
                updated_at=datetime.now(timezone.utc),
            )
        )

        conn.execute(
            history.insert().values(
                id=uuid4(),
                order_id=order_id,
                action="created",
                old_value=None,
                new_value="delivered",
                details={"source": "legacy_backfill", "project_id": str(row["id"])},
                performed_by=row["created_by"],
                performed_at=datetime.now(timezone.utc),
            )
        )
        inserted += 1

    return inserted


def upgrade() -> None:
    conn = op.get_bind()
    backfill_orders(conn)


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(
        sa.text(
            """
            DELETE FROM order_history
             WHERE order_id IN (
               SELECT id FROM \"order\" WHERE order_code LIKE 'LEGACY-%'
             )
            """
        )
    )
    conn.execute(sa.text("DELETE FROM \"order\" WHERE order_code LIKE 'LEGACY-%'"))
