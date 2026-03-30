from math import ceil
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy.orm import Session

from app.core.security import get_current_user
from app.crud.cart import get_projects_page
from app.crud.cart_folder import (
    assign_projects_to_folder,
    create_folder,
    delete_folder,
    get_folder,
    list_folders,
    remove_project_from_folder,
    update_folder,
)
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.cart import CartOut, CartPageOut
from app.schemas.cart_folder import (
    FolderAssignCartsIn,
    FolderAssignCartsOut,
    FolderCreate,
    FolderOut,
    FolderUpdate,
)

router = APIRouter(prefix="/api/cart-folders", tags=["Cart Folders"])


def _raise_from_value_error(exc: ValueError) -> None:
    if str(exc) == "Folder name already exists":
        raise HTTPException(status_code=409, detail=str(exc))
    raise HTTPException(status_code=400, detail=str(exc))


@router.post("/", response_model=FolderOut, status_code=201)
def create_folder_endpoint(
    payload: FolderCreate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        folder = create_folder(db, current_user.id, payload)
    except ValueError as exc:
        _raise_from_value_error(exc)
    return FolderOut(
        id=folder.id,
        name=folder.name,
        description=folder.description,
        cart_count=0,
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


@router.get("/", response_model=list[FolderOut])
def list_folders_endpoint(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    rows = list_folders(db, current_user.id)
    return [
        FolderOut(
            id=folder.id,
            name=folder.name,
            description=folder.description,
            cart_count=cart_count,
            created_at=folder.created_at,
            updated_at=folder.updated_at,
        )
        for folder, cart_count in rows
    ]


@router.put("/{folder_id}", response_model=FolderOut)
def update_folder_endpoint(
    folder_id: UUID,
    payload: FolderUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        folder = update_folder(db, folder_id, current_user.id, payload)
    except ValueError as exc:
        _raise_from_value_error(exc)
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    rows = list_folders(db, current_user.id)
    count_by_id = {row.id: count for row, count in rows}
    return FolderOut(
        id=folder.id,
        name=folder.name,
        description=folder.description,
        cart_count=int(count_by_id.get(folder.id, 0)),
        created_at=folder.created_at,
        updated_at=folder.updated_at,
    )


@router.delete("/{folder_id}", status_code=204, response_class=Response)
def delete_folder_endpoint(
    folder_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    deleted = delete_folder(db, folder_id, current_user.id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Folder not found")
    return Response(status_code=204)


@router.post("/{folder_id}/carts", response_model=FolderAssignCartsOut)
def assign_projects_to_folder_endpoint(
    folder_id: UUID,
    payload: FolderAssignCartsIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    result = assign_projects_to_folder(
        db,
        folder_id=folder_id,
        owner_id=current_user.id,
        cart_ids=payload.cart_ids,
    )
    if result is None:
        raise HTTPException(status_code=404, detail="Folder not found")
    return FolderAssignCartsOut(
        folder_id=result["folder_id"],
        assigned_count=result["assigned_count"],
        skipped_count=result["skipped_count"],
        assigned_cart_ids=result.get("assigned_cart_ids", []),
        skipped=[
            {
                "cart_id": item.get("cart_id"),
                "reason": item.get("reason"),
            }
            for item in result.get("skipped", [])
        ],
    )


@router.delete("/{folder_id}/carts/{cart_id}", status_code=204, response_class=Response)
def remove_project_from_folder_endpoint(
    folder_id: UUID,
    cart_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    removed = remove_project_from_folder(
        db,
        folder_id=folder_id,
        cart_id=cart_id,
        owner_id=current_user.id,
    )
    if not removed:
        raise HTTPException(status_code=404, detail="Folder or cart not found")
    return Response(status_code=204)


@router.get("/{folder_id}/carts", response_model=CartPageOut)
def list_folder_projects_endpoint(
    folder_id: UUID,
    name: Optional[str] = Query(default=None, min_length=1),
    code: Optional[str] = Query(default=None, min_length=1),
    is_teklif: Optional[bool] = Query(default=None),
    paint_status: Optional[str] = Query(default=None),
    glass_status: Optional[str] = Query(default=None),
    production_status: Optional[str] = Query(default=None),
    customer_id: Optional[UUID] = Query(default=None),
    proje_sorted: Optional[bool] = Query(default=None),
    teklifler_sorted: Optional[bool] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    page: int = Query(default=1, ge=1),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    folder = get_folder(db, folder_id, current_user.id)
    if not folder:
        raise HTTPException(status_code=404, detail="Folder not found")

    offset = (page - 1) * limit
    try:
        items, total = get_projects_page(
            db=db,
            owner_id=current_user.id,
            name=name,
            code=code,
            limit=limit,
            offset=offset,
            is_teklif=is_teklif,
            paint_status=paint_status,
            glass_status=glass_status,
            production_status=production_status,
            customer_id=customer_id,
            folder_id=folder_id,
            no_folder=None,
            proje_sorted=proje_sorted,
            teklifler_sorted=teklifler_sorted,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    total_pages = ceil(total / limit) if total > 0 else 0
    return CartPageOut(
        items=[CartOut.from_orm(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )
