import re
import uuid
import json
from datetime import UTC, datetime

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session
from app.services.ai.vector_service import get_vector_service
from app.db.tenant_models import FolderTable, ProjectMemberTable, ProjectTable, DocumentTable


class ProjectRepository:
    def create(self, *, db: Session, name: str, members: list[tuple[str, str]] | None = None) -> ProjectTable:
        now = datetime.now(UTC)
        project = ProjectTable(
            id=self._generate_project_id(name),
            name=name,
            created_at=now,
        )
        db.add(project)
        db.flush()
        self._replace_memberships(
            db=db,
            project_id=project.id,
            members=members or [],
            now=now,
        )
        db.flush()
        db.refresh(project)
        return project

    def list_all(self, *, db: Session) -> list[ProjectTable]:
        return list(db.execute(select(ProjectTable).order_by(ProjectTable.created_at.asc())).scalars())

    def list_by_user(self, *, db: Session, user_id: str) -> list[ProjectTable]:
        """Return all projects the given user is a member of."""
        rows = list(
            db.execute(
                select(ProjectTable)
                .join(ProjectMemberTable, ProjectMemberTable.project_id == ProjectTable.id)
                .where(ProjectMemberTable.user_id == user_id)
                .order_by(ProjectTable.created_at.asc())
            ).scalars()
        )
        return rows

    def list_by_ids(self, *, db: Session, project_ids: list[str]) -> list[ProjectTable]:
        if not project_ids:
            return []
        return list(
            db.execute(
                select(ProjectTable)
                .where(ProjectTable.id.in_(project_ids))
                .order_by(ProjectTable.created_at.asc())
            ).scalars()
        )

    def get_by_id(self, *, db: Session, project_id: str) -> ProjectTable | None:
        return db.execute(select(ProjectTable).where(ProjectTable.id == project_id)).scalar_one_or_none()

    def get_member_user_ids(self, *, db: Session, project_id: str) -> list[str]:
        return list(
            db.execute(
                select(ProjectMemberTable.user_id)
                .where(ProjectMemberTable.project_id == project_id)
                .order_by(ProjectMemberTable.created_at.asc())
            ).scalars()
        )

    def get_members(self, *, db: Session, project_id: str) -> list[tuple[str, str]]:
        """Returns list of (user_id, role) tuples for a project."""
        rows = db.execute(
            select(ProjectMemberTable.user_id, ProjectMemberTable.role)
            .where(ProjectMemberTable.project_id == project_id)
            .order_by(ProjectMemberTable.created_at.asc())
        ).all()
        return [(row.user_id, row.role) for row in rows]

    def get_members_with_details(self, *, db: Session, project_id: str) -> list[dict]:
        """Returns project members enriched with user name, email, avatar_color."""
        from app.db.tenant_models import UserTable
        rows = db.execute(
            select(
                ProjectMemberTable.user_id,
                ProjectMemberTable.role,
                UserTable.name,
                UserTable.email,
                UserTable.avatar_color,
            )
            .join(UserTable, UserTable.id == ProjectMemberTable.user_id)
            .where(ProjectMemberTable.project_id == project_id)
            .order_by(ProjectMemberTable.created_at.asc())
        ).all()
        return [
            {
                "user_id": r.user_id,
                "name": r.name,
                "email": r.email,
                "role": r.role,
                "avatar_color": r.avatar_color,
            }
            for r in rows
        ]

    def get_memberships_for_user(self, *, db: Session, user_id: str) -> list[tuple[str, str]]:
        """Returns list of (project_id, role) tuples for a user."""
        rows = db.execute(
            select(ProjectMemberTable.project_id, ProjectMemberTable.role)
            .where(ProjectMemberTable.user_id == user_id)
            .order_by(ProjectMemberTable.created_at.asc())
        ).all()
        return [(row.project_id, row.role) for row in rows]

    def update(self, *, db: Session, project_id: str, name: str, members: list[tuple[str, str]]) -> ProjectTable | None:
        now = datetime.now(UTC)
        project = db.execute(select(ProjectTable).where(ProjectTable.id == project_id)).scalar_one_or_none()
        if project is None:
            return None
        project.name = name
        self._replace_memberships(
            db=db,
            project_id=project_id,
            members=members,
            now=now,
        )
        db.flush()
        db.refresh(project)
        return project

    def delete(self, *, db: Session, project_id: str) -> bool:
        project = db.execute(select(ProjectTable).where(ProjectTable.id == project_id)).scalar_one_or_none()
        if project is None:
            return False
        db.execute(delete(DocumentTable).where(DocumentTable.project_id == project_id))
        db.execute(delete(FolderTable).where(FolderTable.project_id == project_id))
        db.execute(delete(ProjectMemberTable).where(ProjectMemberTable.project_id == project_id))
        db.delete(project)
        embeddings_exist = db.execute(text("SELECT to_regclass('langchain_pg_embedding')")).scalar() is not None
        if embeddings_exist:
            db.execute(
                text("""
                    DELETE FROM langchain_pg_embedding
                    WHERE cmetadata @> :metadata_filter
                    """),
                {"metadata_filter": json.dumps({"project_id": project_id})}
            )
        return True

    @staticmethod
    def _replace_memberships(*, db: Session, project_id: str, members: list[tuple[str, str]], now: datetime) -> None:
        db.execute(delete(ProjectMemberTable).where(ProjectMemberTable.project_id == project_id))
        for user_id, role in members:
            db.add(
                ProjectMemberTable(
                    id=f"pm_{uuid.uuid4().hex[:12]}",
                    user_id=user_id,
                    project_id=project_id,
                    role=role,
                    created_at=now,
                )
            )

    @staticmethod
    def _generate_project_id(name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        slug = slug[:32] or "project"
        return f"prj_{slug}_{uuid.uuid4().hex[:6]}"


project_repository = ProjectRepository()
