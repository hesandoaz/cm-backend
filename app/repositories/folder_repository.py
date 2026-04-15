import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.db.tenant_models import DocumentTable, FolderTable


class FolderRepository:
    def create_many_for_project(
        self,
        *,
        db: Session,
        project_id: str,
        folders: list[dict[str, str | int]],
    ) -> list[FolderTable]:
        now = datetime.now(UTC)
        for folder in folders:
            db.add(
                FolderTable(
                    id=f"fld_{uuid.uuid4().hex[:12]}",
                    project_id=project_id,
                    name=str(folder["name"]),
                    path=str(folder["path"]),
                    parent_id=None,
                    sort_order=int(folder["sort_order"]),
                    created_at=now,
                )
            )
        db.flush()
        return self.list_by_project_id(db=db, project_id=project_id)

    def upsert_many_for_project(
        self,
        *,
        db: Session,
        project_id: str,
        folders: list[dict[str, str | int | None]],
    ) -> list[FolderTable]:
        now = datetime.now(UTC)
        existing = {
            folder.id: folder
            for folder in db.execute(
                select(FolderTable).where(FolderTable.project_id == project_id)
            ).scalars()
        }
        existing_by_path = {folder.path: folder for folder in existing.values()}
        retained_folder_ids: set[str] = set()
        for folder_input in folders:
            folder_id = folder_input.get("id")
            if folder_id and folder_id in existing:
                row = existing[str(folder_id)]
                row.name = str(folder_input["name"])
                row.path = str(folder_input["path"])
                row.sort_order = int(folder_input["sort_order"])
                retained_folder_ids.add(row.id)
                continue

            path = str(folder_input["path"])
            if path in existing_by_path:
                row = existing_by_path[path]
                row.name = str(folder_input["name"])
                row.sort_order = int(folder_input["sort_order"])
                retained_folder_ids.add(row.id)
                continue

            new_row = FolderTable(
                id=f"fld_{uuid.uuid4().hex[:12]}",
                project_id=project_id,
                name=str(folder_input["name"]),
                path=path,
                parent_id=None,
                sort_order=int(folder_input["sort_order"]),
                created_at=now,
            )
            db.add(new_row)
            db.flush()
            retained_folder_ids.add(new_row.id)

        removed_folder_ids = [folder_id for folder_id in existing if folder_id not in retained_folder_ids]
        if removed_folder_ids:
            folder_document_counts = self.count_documents_by_folder_ids(db=db, folder_ids=removed_folder_ids)
            blocked = [folder_id for folder_id, count in folder_document_counts.items() if count > 0]
            if blocked:
                blocked_names = [existing[folder_id].name for folder_id in blocked if folder_id in existing]
                raise ValueError(
                    "Cannot delete folders that contain documents: " + ", ".join(blocked_names)
                )
            db.execute(delete(FolderTable).where(FolderTable.id.in_(removed_folder_ids)))

        db.flush()
        return self.list_by_project_id(db=db, project_id=project_id)

    def get_by_id(self, *, db: Session, folder_id: str) -> FolderTable | None:
        return db.execute(select(FolderTable).where(FolderTable.id == folder_id)).scalar_one_or_none()

    def create_one(
        self,
        *,
        db: Session,
        project_id: str,
        name: str,
        parent_id: str | None = None,
        sort_order: int = 0,
    ) -> FolderTable:
        now = datetime.now(UTC)
        if parent_id:
            parent = self.get_by_id(db=db, folder_id=parent_id)
            if parent is None or parent.project_id != project_id:
                raise ValueError("Parent folder not found in this project")
            path = f"{parent.path}/{name}"
        else:
            path = f"/{name}"

        folder = FolderTable(
            id=f"fld_{uuid.uuid4().hex[:12]}",
            project_id=project_id,
            name=name,
            path=path,
            parent_id=parent_id,
            sort_order=sort_order,
            created_at=now,
        )
        db.add(folder)
        db.flush()
        return folder

    def rename(self, *, db: Session, folder_id: str, name: str) -> FolderTable | None:
        folder = self.get_by_id(db=db, folder_id=folder_id)
        if folder is None:
            return None
        old_path = folder.path
        if folder.parent_id:
            parent = self.get_by_id(db=db, folder_id=folder.parent_id)
            new_path = f"{parent.path}/{name}" if parent else f"/{name}"
        else:
            new_path = f"/{name}"
        folder.name = name
        folder.path = new_path
        # Update child folder paths
        children = list(
            db.execute(
                select(FolderTable).where(FolderTable.path.like(f"{old_path}/%"))
            ).scalars()
        )
        for child in children:
            child.path = new_path + child.path[len(old_path):]
        db.flush()
        return folder

    def delete_one(self, *, db: Session, folder_id: str) -> FolderTable | None:
        folder = self.get_by_id(db=db, folder_id=folder_id)
        if folder is None:
            return None
        # Check for documents in this folder
        doc_counts = self.count_documents_by_folder_ids(db=db, folder_ids=[folder_id])
        if doc_counts.get(folder_id, 0) > 0:
            raise ValueError(f"Cannot delete folder '{folder.name}': it contains documents")
        # Check for child folders
        children = list(
            db.execute(
                select(FolderTable).where(FolderTable.parent_id == folder_id)
            ).scalars()
        )
        if children:
            raise ValueError(f"Cannot delete folder '{folder.name}': it contains sub-folders")
        db.delete(folder)
        db.flush()
        return folder

    def list_by_project_id(self, *, db: Session, project_id: str) -> list[FolderTable]:
        return list(
            db.execute(
                select(FolderTable)
                .where(FolderTable.project_id == project_id)
                .order_by(FolderTable.sort_order.asc(), FolderTable.name.asc())
            ).scalars()
        )

    @staticmethod
    def count_documents_by_folder_ids(*, db: Session, folder_ids: list[str]) -> dict[str, int]:
        if not folder_ids:
            return {}
        rows = db.execute(
            select(DocumentTable.folder_id)
            .where(DocumentTable.folder_id.in_(folder_ids))
        ).scalars()
        counts: dict[str, int] = {folder_id: 0 for folder_id in folder_ids}
        for folder_id in rows:
            counts[folder_id] = counts.get(folder_id, 0) + 1
        return counts


folder_repository = FolderRepository()
