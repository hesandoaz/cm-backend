from sqlalchemy.orm import Session

from app.repositories.notification_repository import notification_repository


def send_notification(
    *,
    db: Session,
    user_id: str,
    type: str,
    title: str,
    body: str | None = None,
    link: str | None = None,
) -> None:
    """Create a notification for a user. Call from any service or route handler."""
    notification_repository.create(
        db=db,
        user_id=user_id,
        type=type,
        title=title,
        body=body,
        link=link,
    )
