from collections import OrderedDict
from typing import Dict, List, Optional, Tuple
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy import and_
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.models.cart import Cart
from app.models.cart_folder import CartFolder
from app.schemas.cart_folder import FolderCreate, FolderUpdate


def _normalize_name(name: str) -> str:
    normalized = (name or "").strip()
    if not normalized:
        raise ValueError("Folder name cannot be empty")
    return normalized


def _normalize_description(description: Optional[str]) -> Optional[str]:
    if description is None:
        return None
    text = description.strip()
    return text or None


def _dedupe_ids(values: List[UUID]) -> List[UUID]:
    return list(OrderedDict((value, True) for value in values).keys())


def create_folder(db: Session, owner_id: UUID, payload: FolderCreate) -> CartFolder:
    folder = CartFolder(
        id=uuid4(),
        name=_normalize_name(payload.name),
        description=_normalize_description(payload.description),
        created_by=owner_id,
        is_active=True,
    )
    db.add(folder)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ValueError("Folder name already exists")
    db.refresh(folder)
    return folder


def get_folder(db: Session, folder_id: UUID, owner_id: UUID) -> Optional[CartFolder]:
    return (
        db.query(CartFolder)
        .filter(
            CartFolder.id == folder_id,
            CartFolder.created_by == owner_id,
            CartFolder.is_active == True,  # noqa: E712
        )
        .first()
    )


def list_folders(db: Session, owner_id: UUID) -> List[Tuple[CartFolder, int]]:
    rows = (
        db.query(
            CartFolder,
            func.count(Cart.id).label("cart_count"),
        )
        .outerjoin(
            Cart,
            and_(
                Cart.folder_id == CartFolder.id,
                Cart.created_by == owner_id,
            ),
        )
        .filter(
            CartFolder.created_by == owner_id,
            CartFolder.is_active == True,  # noqa: E712
        )
        .group_by(CartFolder.id)
        .order_by(CartFolder.name.asc())
        .all()
    )
    return [(folder, int(cart_count or 0)) for folder, cart_count in rows]


def update_folder(
    db: Session,
    folder_id: UUID,
    owner_id: UUID,
    payload: FolderUpdate,
) -> Optional[CartFolder]:
    folder = get_folder(db, folder_id, owner_id)
    if not folder:
        return None

    if payload.name is not None:
        folder.name = _normalize_name(payload.name)
    if payload.description is not None:
        folder.description = _normalize_description(payload.description)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ValueError("Folder name already exists")
    db.refresh(folder)
    return folder


def delete_folder(db: Session, folder_id: UUID, owner_id: UUID) -> bool:
    folder = get_folder(db, folder_id, owner_id)
    if not folder:
        return False

    (
        db.query(Cart)
        .filter(
            Cart.created_by == owner_id,
            Cart.folder_id == folder_id,
        )
        .update({"folder_id": None}, synchronize_session=False)
    )
    folder.is_active = False
    db.commit()
    return True


def assign_projects_to_folder(
    db: Session,
    folder_id: UUID,
    owner_id: UUID,
    cart_ids: List[UUID],
) -> Optional[Dict]:
    folder = get_folder(db, folder_id, owner_id)
    if not folder:
        return None

    deduped_ids = _dedupe_ids(cart_ids)
    if not deduped_ids:
        return {
            "folder_id": folder_id,
            "assigned_count": 0,
            "skipped_count": 0,
            "assigned_cart_ids": [],
            "skipped": [],
        }

    rows = (
        db.query(Cart.id, Cart.folder_id)
        .filter(
            Cart.id.in_(deduped_ids),
            Cart.created_by == owner_id,
        )
        .all()
    )
    carts_by_id: Dict[UUID, UUID] = {cart_id: current_folder_id for cart_id, current_folder_id in rows}

    assigned_cart_ids: List[UUID] = []
    skipped: List[Dict] = []

    for cart_id in deduped_ids:
        if cart_id not in carts_by_id:
            skipped.append({"cart_id": cart_id, "reason": "not_found"})
            continue
        current_folder_id = carts_by_id[cart_id]
        if current_folder_id == folder_id:
            skipped.append({"cart_id": cart_id, "reason": "already_assigned"})
            continue

        (
            db.query(Cart)
            .filter(
                Cart.id == cart_id,
                Cart.created_by == owner_id,
            )
            .update({"folder_id": folder_id}, synchronize_session=False)
        )
        assigned_cart_ids.append(cart_id)

    db.commit()

    return {
        "folder_id": folder_id,
        "assigned_count": len(assigned_cart_ids),
        "skipped_count": len(skipped),
        "assigned_cart_ids": assigned_cart_ids,
        "skipped": skipped,
    }


def remove_project_from_folder(
    db: Session,
    folder_id: UUID,
    cart_id: UUID,
    owner_id: UUID,
) -> bool:
    folder = get_folder(db, folder_id, owner_id)
    if not folder:
        return False

    cart = (
        db.query(Cart)
        .filter(
            Cart.id == cart_id,
            Cart.created_by == owner_id,
            Cart.folder_id == folder_id,
        )
        .first()
    )
    if not cart:
        return False

    cart.folder_id = None
    db.commit()
    return True
