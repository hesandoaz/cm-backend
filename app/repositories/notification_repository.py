import uuid
from datetime import datetime, UTC

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.tenant_models import NotificationTable


class NotificationRepository:

    def list_by_user(
        self,
        *,
        db: Session,
        user_id: str,
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[NotificationTable], int]:
        base = select(NotificationTable).where(NotificationTable.user_id == user_id)
        total = db.execute(
            select(func.count()).select_from(base.subquery())
        ).scalar_one()
        rows = db.execute(
            base.order_by(NotificationTable.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).scalars().all()
        return list(rows), total

    def count_unread(self, *, db: Session, user_id: str) -> int:
        return db.execute(
            select(func.count())
            .where(NotificationTable.user_id == user_id)
            .where(NotificationTable.is_read == False)  # noqa: E712
        ).scalar_one()

    def mark_as_read(
        self,
        *,
        db: Session,
        notification_id: str,
        user_id: str,
    ) -> NotificationTable | None:
        row = db.execute(
            select(NotificationTable)
            .where(NotificationTable.id == notification_id)
            .where(NotificationTable.user_id == user_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        row.is_read = True
        db.flush()
        return row

    def mark_all_read(self, *, db: Session, user_id: str) -> int:
        result = db.execute(
            update(NotificationTable)
            .where(NotificationTable.user_id == user_id)
            .where(NotificationTable.is_read == False)  # noqa: E712
            .values(is_read=True)
        )
        db.flush()
        return result.rowcount

    def create(
        self,
        *,
        db: Session,
        user_id: str,
        type: str,
        title: str,
        body: str | None = None,
        link: str | None = None,
    ) -> NotificationTable:
        notification = NotificationTable(
            id=f"ntf_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            type=type,
            title=title,
            body=body,
            link=link,
            is_read=False,
            created_at=datetime.now(UTC),
        )
        db.add(notification)
        db.flush()
        return notification


notification_repository = NotificationRepository()
