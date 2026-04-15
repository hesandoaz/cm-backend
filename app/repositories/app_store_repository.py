from datetime import UTC, datetime

from sqlalchemy import select, and_
from sqlalchemy.orm import Session
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.db.tenant_models import ProjectAppTable


class AppStoreRepository:

    def list_by_project(self, project_id: str, db: Session) -> list[ProjectAppTable]:
        return list(
            db.execute(
                select(ProjectAppTable)
                .where(ProjectAppTable.project_id == project_id)
                .order_by(ProjectAppTable.app_id)
            ).scalars().all()
        )

    def is_app_enabled(self, project_id: str, app_id: str, db: Session) -> bool:
        row = db.execute(
            select(ProjectAppTable.enabled)
            .where(and_(ProjectAppTable.project_id == project_id, ProjectAppTable.app_id == app_id))
        ).scalar_one_or_none()
        return bool(row) if row is not None else False

    def upsert(
        self,
        *,
        id: str,
        project_id: str,
        app_id: str,
        enabled: bool,
        enabled_by: str,
        db: Session,
    ) -> ProjectAppTable:
        now = datetime.now(UTC)
        stmt = (
            pg_insert(ProjectAppTable)
            .values(
                id=id,
                project_id=project_id,
                app_id=app_id,
                enabled=enabled,
                enabled_by=enabled_by,
                created_at=now,
                updated_at=now,
            )
            .on_conflict_do_update(
                constraint="uq_project_app",
                set_=dict(enabled=enabled, enabled_by=enabled_by, updated_at=now),
            )
            .returning(ProjectAppTable)
        )
        row = db.execute(stmt).scalar_one()
        db.commit()
        return row


app_store_repository = AppStoreRepository()
