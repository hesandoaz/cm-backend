from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.tenant_models import (
    DocumentTable,
    FolderTable,
    ProjectMemberTable,
    ProjectTable,
    TaskBoardTable,
    TaskTable,
)
from app.models.auth import Role
from app.schemas.search import (
    GlobalSearchResponse,
    RecentTaskItem,
    SearchResultContentMatch,
    SearchResultDocument,
    SearchResultFolder,
    SearchResultProject,
    SearchResultTask,
)


def _extract_snippet(text: str, query: str, radius: int = 60) -> str:
    lower = text.lower()
    idx = lower.find(query.lower())
    if idx == -1:
        return text[:radius * 2].strip() + ("…" if len(text) > radius * 2 else "")
    start = max(0, idx - radius)
    end = min(len(text), idx + len(query) + radius)
    snippet = text[start:end].strip()
    if start > 0:
        snippet = "…" + snippet
    if end < len(text):
        snippet = snippet + "…"
    return snippet


class SearchRepository:

    def search(
        self,
        *,
        db: Session,
        query: str,
        user_id: str,
        role: Role,
    ) -> GlobalSearchResponse:
        pattern = f"%{query}%"

        # Determine accessible project IDs
        if role in (Role.ADMIN, Role.SUPERADMIN):
            accessible_project_ids = None  # None means all
        else:
            rows = db.execute(
                select(ProjectMemberTable.project_id)
                .where(ProjectMemberTable.user_id == user_id)
            ).scalars().all()
            accessible_project_ids = list(rows)
            if not accessible_project_ids:
                return GlobalSearchResponse()

        projects = self._search_projects(db, pattern, accessible_project_ids)
        documents = self._search_documents(db, pattern, accessible_project_ids)
        tasks = self._search_tasks(db, pattern, accessible_project_ids)
        folders = self._search_folders(db, pattern, accessible_project_ids)
        content_matches = self._search_content(db, query, pattern, accessible_project_ids)

        return GlobalSearchResponse(
            projects=projects,
            documents=documents,
            tasks=tasks,
            folders=folders,
            content_matches=content_matches,
        )

    def _search_projects(
        self, db: Session, pattern: str, accessible_ids: list[str] | None, limit: int = 5,
    ) -> list[SearchResultProject]:
        stmt = select(ProjectTable).where(ProjectTable.name.ilike(pattern))
        if accessible_ids is not None:
            stmt = stmt.where(ProjectTable.id.in_(accessible_ids))
        stmt = stmt.order_by(ProjectTable.name).limit(limit)
        rows = db.execute(stmt).scalars().all()
        return [SearchResultProject(id=r.id, name=r.name) for r in rows]

    def _search_documents(
        self, db: Session, pattern: str, accessible_ids: list[str] | None, limit: int = 8,
    ) -> list[SearchResultDocument]:
        stmt = (
            select(DocumentTable, FolderTable.name.label("folder_name"), ProjectTable.name.label("project_name"))
            .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
            .join(ProjectTable, ProjectTable.id == DocumentTable.project_id)
            .where(DocumentTable.title.ilike(pattern) | DocumentTable.file_name.ilike(pattern))
        )
        if accessible_ids is not None:
            stmt = stmt.where(DocumentTable.project_id.in_(accessible_ids))
        stmt = stmt.order_by(DocumentTable.updated_at.desc()).limit(limit)
        rows = db.execute(stmt).all()
        return [
            SearchResultDocument(
                id=doc.id,
                project_id=doc.project_id,
                project_name=project_name,
                title=doc.title,
                file_name=doc.file_name,
                folder_name=folder_name,
                status=doc.status,
            )
            for doc, folder_name, project_name in rows
        ]

    def _search_tasks(
        self, db: Session, pattern: str, accessible_ids: list[str] | None, limit: int = 8,
    ) -> list[SearchResultTask]:
        stmt = (
            select(TaskTable, TaskBoardTable.name.label("board_name"), ProjectTable.name.label("project_name"))
            .join(TaskBoardTable, TaskBoardTable.id == TaskTable.board_id)
            .join(ProjectTable, ProjectTable.id == TaskTable.project_id)
            .where(TaskTable.name.ilike(pattern))
        )
        if accessible_ids is not None:
            stmt = stmt.where(TaskTable.project_id.in_(accessible_ids))
        stmt = stmt.order_by(TaskTable.updated_at.desc()).limit(limit)
        rows = db.execute(stmt).all()
        return [
            SearchResultTask(
                id=task.id,
                project_id=task.project_id,
                project_name=project_name,
                board_id=task.board_id,
                board_name=board_name,
                name=task.name,
                status=task.status,
                priority=task.priority,
            )
            for task, board_name, project_name in rows
        ]

    def _search_folders(
        self, db: Session, pattern: str, accessible_ids: list[str] | None, limit: int = 5,
    ) -> list[SearchResultFolder]:
        stmt = (
            select(FolderTable, ProjectTable.name.label("project_name"))
            .join(ProjectTable, ProjectTable.id == FolderTable.project_id)
            .where(FolderTable.name.ilike(pattern))
        )
        if accessible_ids is not None:
            stmt = stmt.where(FolderTable.project_id.in_(accessible_ids))
        stmt = stmt.order_by(FolderTable.name).limit(limit)
        rows = db.execute(stmt).all()
        return [
            SearchResultFolder(
                id=folder.id,
                project_id=folder.project_id,
                project_name=project_name,
                name=folder.name,
                path=folder.path,
            )
            for folder, project_name in rows
        ]

    def _search_content(
        self, db: Session, query: str, pattern: str, accessible_ids: list[str] | None, limit: int = 5,
    ) -> list[SearchResultContentMatch]:
        stmt = (
            select(DocumentTable, ProjectTable.name.label("project_name"))
            .join(ProjectTable, ProjectTable.id == DocumentTable.project_id)
            .where(DocumentTable.status == "completed")
            .where(DocumentTable.extraction_preview.ilike(pattern))
        )
        if accessible_ids is not None:
            stmt = stmt.where(DocumentTable.project_id.in_(accessible_ids))
        stmt = stmt.order_by(DocumentTable.updated_at.desc()).limit(limit)
        rows = db.execute(stmt).all()
        return [
            SearchResultContentMatch(
                document_id=doc.id,
                project_id=doc.project_id,
                project_name=project_name,
                title=doc.title,
                snippet=_extract_snippet(doc.extraction_preview or "", query),
            )
            for doc, project_name in rows
        ]


    def get_recent_tasks(
        self,
        *,
        db: Session,
        user_id: str,
        role: Role,
        limit: int = 8,
    ) -> list[RecentTaskItem]:
        if role in (Role.ADMIN, Role.SUPERADMIN):
            accessible_project_ids = None
        else:
            rows = db.execute(
                select(ProjectMemberTable.project_id)
                .where(ProjectMemberTable.user_id == user_id)
            ).scalars().all()
            accessible_project_ids = list(rows)
            if not accessible_project_ids:
                return []

        stmt = (
            select(TaskTable, TaskBoardTable.name.label("board_name"), ProjectTable.name.label("project_name"))
            .join(TaskBoardTable, TaskBoardTable.id == TaskTable.board_id)
            .join(ProjectTable, ProjectTable.id == TaskTable.project_id)
            .where(TaskTable.status != "done")
        )
        if accessible_project_ids is not None:
            stmt = stmt.where(TaskTable.project_id.in_(accessible_project_ids))
        stmt = stmt.order_by(TaskTable.updated_at.desc()).limit(limit)
        rows = db.execute(stmt).all()
        return [
            RecentTaskItem(
                id=task.id,
                project_id=task.project_id,
                project_name=project_name,
                board_id=task.board_id,
                board_name=board_name,
                name=task.name,
                status=task.status,
                priority=task.priority,
            )
            for task, board_name, project_name in rows
        ]


search_repository = SearchRepository()
