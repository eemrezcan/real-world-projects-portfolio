from __future__ import annotations

from uuid import UUID

from sqlalchemy import asc
from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.models.app_user import AppUser
from app.models.order import Order
from app.models.order_note import OrderNote


def _attach_note_user_fields(note: OrderNote, user: AppUser | None) -> None:
    setattr(note, "creator_name", getattr(user, "name", None))
    setattr(note, "creator_role", getattr(user, "role", None))


def _ensure_note_write_permission(*, actor: AppUser, note: OrderNote) -> None:
    if actor.role == "admin":
        return
    if note.created_by != actor.id:
        raise ValueError("Forbidden")


def get_order_note_by_id(db: Session, *, order_id: UUID, note_id: UUID) -> OrderNote | None:
    row = (
        db.query(OrderNote, AppUser)
        .outerjoin(AppUser, AppUser.id == OrderNote.created_by)
        .filter(
            OrderNote.id == note_id,
            OrderNote.order_id == order_id,
        )
        .first()
    )
    if row is None:
        return None
    note, user = row
    _attach_note_user_fields(note, user)
    return note


def add_note(
    db: Session,
    *,
    order: Order,
    data,
    created_by: UUID,
) -> OrderNote:
    row = OrderNote(
        order_id=order.id,
        visibility=data.visibility,
        content=data.content.strip(),
        created_by=created_by,
    )
    db.add(row)
    db.flush()

    creator = db.query(AppUser).filter(AppUser.id == created_by).first()
    _attach_note_user_fields(row, creator)

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="note_added",
        old_value=None,
        new_value=row.visibility,
        details={"note_id": str(row.id)},
        performed_by=created_by,
    )
    return row


def update_note(
    db: Session,
    *,
    order: Order,
    note_id: UUID,
    data,
    actor: AppUser,
) -> OrderNote:
    row = get_order_note_by_id(db, order_id=order.id, note_id=note_id)
    if row is None:
        raise ValueError("Order note not found")
    _ensure_note_write_permission(actor=actor, note=row)

    payload = data.dict(exclude_unset=True)
    old_content = row.content
    old_visibility = row.visibility

    if "content" in payload and payload["content"] is not None:
        row.content = payload["content"].strip()
    if "visibility" in payload and payload["visibility"] is not None:
        row.visibility = payload["visibility"]

    db.add(row)
    db.flush()
    user = db.query(AppUser).filter(AppUser.id == row.created_by).first()
    _attach_note_user_fields(row, user)

    changed_fields: dict[str, dict[str, str | None]] = {}
    if old_content != row.content:
        changed_fields["content"] = {"old": old_content, "new": row.content}
    if old_visibility != row.visibility:
        changed_fields["visibility"] = {"old": old_visibility, "new": row.visibility}
    if changed_fields:
        order_crud.add_order_history(
            db,
            order_id=order.id,
            action="note_updated",
            old_value=old_visibility,
            new_value=row.visibility,
            details={"note_id": str(row.id), "changed_fields": changed_fields},
            performed_by=actor.id,
        )
    return row


def delete_note(
    db: Session,
    *,
    order: Order,
    note_id: UUID,
    actor: AppUser,
) -> None:
    row = get_order_note_by_id(db, order_id=order.id, note_id=note_id)
    if row is None:
        raise ValueError("Order note not found")
    _ensure_note_write_permission(actor=actor, note=row)
    deleted_note_id = str(row.id)
    deleted_visibility = row.visibility
    db.delete(row)
    db.flush()
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="note_deleted",
        old_value=deleted_visibility,
        new_value=None,
        details={"note_id": deleted_note_id},
        performed_by=actor.id,
    )


def get_order_notes(
    db: Session,
    *,
    order_id: UUID,
    visibility: str | None = None,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[OrderNote], int]:
    query = (
        db.query(OrderNote, AppUser)
        .outerjoin(AppUser, AppUser.id == OrderNote.created_by)
        .filter(OrderNote.order_id == order_id)
    )
    if visibility is not None:
        query = query.filter(OrderNote.visibility == visibility)

    total = query.order_by(None).count()
    rows = query.order_by(asc(OrderNote.created_at), asc(OrderNote.id)).offset((page - 1) * limit).limit(limit).all()

    out: list[OrderNote] = []
    for note, user in rows:
        _attach_note_user_fields(note, user)
        out.append(note)
    return out, total
