from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.api.v1.authz import CurrentUserClaims, get_current_user_claims
from app.api.v1.deps import get_tenant_db
from app.repositories.notification_repository import notification_repository
from app.schemas.notification import NotificationListResponse, NotificationOut, UnreadCountResponse

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("", response_model=NotificationListResponse)
def list_notifications(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> NotificationListResponse:
    rows, total = notification_repository.list_by_user(
        db=db, user_id=claims.user_id, limit=limit, offset=offset,
    )
    return NotificationListResponse(
        notifications=[
            NotificationOut(
                id=n.id,
                type=n.type,
                title=n.title,
                body=n.body,
                link=n.link,
                is_read=n.is_read,
                created_at=n.created_at,
            )
            for n in rows
        ],
        total=total,
    )


@router.get("/unread-count", response_model=UnreadCountResponse)
def get_unread_count(
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> UnreadCountResponse:
    count = notification_repository.count_unread(db=db, user_id=claims.user_id)
    return UnreadCountResponse(count=count)


@router.patch("/mark-all-read")
def mark_all_notifications_read(
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> dict:
    updated = notification_repository.mark_all_read(db=db, user_id=claims.user_id)
    return {"updated": updated}


@router.patch("/{notification_id}/read", response_model=NotificationOut)
def mark_notification_read(
    notification_id: str = Path(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> NotificationOut:
    row = notification_repository.mark_as_read(
        db=db, notification_id=notification_id, user_id=claims.user_id,
    )
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Notification not found")
    return NotificationOut(
        id=row.id,
        type=row.type,
        title=row.title,
        body=row.body,
        link=row.link,
        is_read=row.is_read,
        created_at=row.created_at,
    )
