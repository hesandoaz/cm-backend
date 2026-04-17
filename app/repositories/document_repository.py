import json
import math
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete as sa_delete, func, select, text
from sqlalchemy.orm import Session

from app.db.tenant_models import DocumentApprovalTable, DocumentTable, FolderTable
from app.schemas.project import DocumentCreateResponse
from app.core.settings import get_settings

DOCUMENT_STATUS_FLOW = ("draft", "uploaded", "parsing", "chunking", "ingesting", "summarizing_document", "comparing_changes", "summarizing_changes", "deleting_old_version", "completed", "failed")

WORKFLOW_STATUSES = ("none", "pending_review", "under_review", "approved", "rejected", "revision_requested")

WORKFLOW_TRANSITIONS: dict[str, dict[str, str]] = {
    "submit":           {"none": "pending_review", "rejected": "pending_review", "revision_requested": "pending_review"},
    "withdraw":         {"pending_review": "none"},
    "start_review":     {"pending_review": "under_review"},
    "approve":          {"under_review": "approved"},
    "reject":           {"under_review": "rejected"},
    "request_revision": {"under_review": "revision_requested"},
}

class DocumentRepository:
    def create(
        self,
        *,
        db: Session,
        project_id: str,
        folder_id: str,
        title: str,
        file_name: str,
        status: str,
        storage_key: str | None,
        content_type: str | None,
        size_bytes: int | None,
        created_by: str,
        work_type: str | None = None,
        category: str | None = None,
    ) -> DocumentTable:
        now = datetime.now(UTC)
        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        row = DocumentTable(
            id=document_id,
            project_id=project_id,
            folder_id=folder_id,
            title=title,
            file_name=file_name,
            status=status,
            storage_key=storage_key,
            content_type=content_type,
            size_bytes=size_bytes,
            extracted_page_count=None,
            detected_language=None,
            extraction_preview=None,
            last_processed_at=None,
            worker_claimed_by=None,
            worker_claimed_at=None,
            worker_lease_expires_at=None,
            work_type=work_type,
            category=category,
            keywords=[],
            change_logs_summary=None,
            change_logs={
                "deleted_changes": [],
                "updated_changes": [],
                "new_changes": [],
            },
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        created = self.get_by_id(db=db, document_id=document_id)
        if created is None:
            raise RuntimeError("Document was not persisted correctly")
        return created

    def list_by_project_id(
        self,
        *,
        db: Session,
        project_id: str,
        folder_id: str | None = None,
        status: str | None = None,
        search: str | None = None,
        work_type: str | None = None,
        category: str | None = None,
    ) -> list[tuple[DocumentTable, str, str]]:
        statement = (
            select(DocumentTable, FolderTable.name, FolderTable.path)
            .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
            .where(DocumentTable.project_id == project_id)
        )
        if folder_id:
            statement = statement.where(DocumentTable.folder_id == folder_id)
        if status:
            statement = statement.where(DocumentTable.status == status)
        if search:
            pattern = f"%{search}%"
            statement = statement.where(
                DocumentTable.title.ilike(pattern) | DocumentTable.file_name.ilike(pattern)
            )
        if work_type:
            statement = statement.where(DocumentTable.work_type == work_type)
        if category:
            statement = statement.where(DocumentTable.category == category)

        rows = db.execute(statement.order_by(DocumentTable.created_at.desc())).all()
        return [(document, folder_name, folder_path) for document, folder_name, folder_path in rows]

    def list_for_worker(self, *, db: Session, status: str, limit: int) -> list[tuple[DocumentTable, str, str]]:
        now = datetime.now(UTC)
        rows = db.execute(
            select(DocumentTable, FolderTable.name, FolderTable.path)
            .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
            .where(DocumentTable.status == status)
            .where(
                (DocumentTable.worker_lease_expires_at.is_(None))
                | (DocumentTable.worker_lease_expires_at < now)
            )
            .order_by(DocumentTable.created_at.asc())
            .limit(limit)
        ).all()
        return [(document, folder_name, folder_path) for document, folder_name, folder_path in rows]

    # Statuses that indicate a document is stuck mid-processing (worker crashed)
    _STUCK_PROCESSING_STATUSES = {"parsing", "chunking", "ingesting", "summarizing_document", "comparing_changes", "summarizing_changes", "deleting_old_version"}

    def claim_next_for_worker(
        self,
        *,
        db: Session,
        status: str,
        worker_name: str,
    ) -> tuple[DocumentTable, str, str] | None:
        now = datetime.now(UTC)
        lease_minutes = get_settings().worker_claim_lease_minutes

        # First try: documents with the requested status and no/expired lease
        row = db.execute(
            select(DocumentTable, FolderTable.name, FolderTable.path)
            .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
            .where(DocumentTable.status == status)
            .where(
                (DocumentTable.worker_lease_expires_at.is_(None))
                | (DocumentTable.worker_lease_expires_at < now)
            )
            .order_by(DocumentTable.created_at.asc())
            .limit(1)
        ).first()

        # Second try: recover documents stuck in processing states with expired leases
        if row is None:
            row = db.execute(
                select(DocumentTable, FolderTable.name, FolderTable.path)
                .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
                .where(DocumentTable.status.in_(self._STUCK_PROCESSING_STATUSES))
                .where(DocumentTable.worker_lease_expires_at < now)
                .order_by(DocumentTable.created_at.asc())
                .limit(1)
            ).first()
        if row is None:
            return None

        document, folder_name, folder_path = row
        # Reset stuck documents back to "uploaded" so the pipeline starts fresh
        if document.status in self._STUCK_PROCESSING_STATUSES:
            document.status = "uploaded"
        document.worker_claimed_by = worker_name
        document.worker_claimed_at = now
        document.worker_lease_expires_at = now + timedelta(minutes=lease_minutes)
        db.flush()
        return document, folder_name, folder_path

    def get_by_id(self, *, db: Session, document_id: str) -> DocumentTable | None:
        return db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()

    def get_with_folder_by_id(self, *, db: Session, document_id: str) -> tuple[DocumentTable, str, str] | None:
        row = db.execute(
            select(DocumentTable, FolderTable.name, FolderTable.path)
            .join(FolderTable, FolderTable.id == DocumentTable.folder_id)
            .where(DocumentTable.id == document_id)
        ).one_or_none()
        if row is None:
            return None
        document, folder_name, folder_path = row
        return document, folder_name, folder_path

    def folder_belongs_to_project(self, *, db: Session, folder_id: str, project_id: str) -> bool:
        row = db.execute(
            select(FolderTable.id)
            .where(FolderTable.id == folder_id)
            .where(FolderTable.project_id == project_id)
        ).first()
        return row is not None

    def count_by_project(self, *, db: Session, project_id: str) -> int:
        return db.execute(
            select(func.count()).select_from(DocumentTable).where(DocumentTable.project_id == project_id)
        ).scalar_one()

    def count_by_status(self, *, db: Session, project_id: str, status: str) -> int:
        return db.execute(
            select(func.count())
            .select_from(DocumentTable)
            .where(DocumentTable.project_id == project_id)
            .where(DocumentTable.status == status)
        ).scalar_one()

    def count_processing(self, *, db: Session, project_id: str) -> int:
        processing_statuses = ("uploaded", "parsing", "chunking", "ingesting")
        return db.execute(
            select(func.count())
            .select_from(DocumentTable)
            .where(DocumentTable.project_id == project_id)
            .where(DocumentTable.status.in_(processing_statuses))
        ).scalar_one()

    def list_recent(self, *, db: Session, project_id: str, limit: int = 10) -> list[DocumentTable]:
        rows = db.execute(
            select(DocumentTable)
            .where(DocumentTable.project_id == project_id)
            .order_by(DocumentTable.updated_at.desc())
            .limit(limit)
        ).scalars().all()
        return list(rows)

    # -- version helpers --

    def list_versions(self, *, db: Session, original_document_id: str) -> list[DocumentTable]:
        """Return all versions in the document family, ordered oldest-first."""
        rows = db.execute(
            select(DocumentTable)
            .where(
                (DocumentTable.id == original_document_id)
                | (DocumentTable.original_document_id == original_document_id)
            )
            .order_by(DocumentTable.version.asc())
        ).scalars().all()
        return list(rows)

    def get_previous_version_id(self, *, db: Session, original_document_id: str, version: int) -> str | None:
        """Return the document ID of the version immediately before the given version."""
        if version <= 1:
            return None
        row = db.execute(
            select(DocumentTable.id)
            .where(
                (DocumentTable.id == original_document_id)
                | (DocumentTable.original_document_id == original_document_id)
            )
            .where(DocumentTable.version == version - 1)
        ).scalar_one_or_none()
        return row

    def get_latest_version_number(self, *, db: Session, original_document_id: str) -> int:
        result = db.execute(
            select(func.max(DocumentTable.version)).where(
                (DocumentTable.id == original_document_id)
                | (DocumentTable.original_document_id == original_document_id)
            )
        ).scalar_one_or_none()
        return result or 1

    def create_new_version(
        self,
        *,
        db: Session,
        original_document_id: str,
        project_id: str,
        folder_id: str,
        title: str,
        file_name: str,
        storage_key: str | None,
        content_type: str | None,
        size_bytes: int | None,
        created_by: str,
        work_type: str | None = None,
        category: str | None = None,
    ) -> DocumentTable:
        next_version = self.get_latest_version_number(db=db, original_document_id=original_document_id) + 1
        now = datetime.now(UTC)
        document_id = f"doc_{uuid.uuid4().hex[:12]}"
        row = DocumentTable(
            id=document_id,
            project_id=project_id,
            folder_id=folder_id,
            title=title,
            file_name=file_name,
            status="uploaded",
            storage_key=storage_key,
            content_type=content_type,
            size_bytes=size_bytes,
            work_type=work_type,
            category=category,
            version=next_version,
            original_document_id=original_document_id,
            extracted_page_count=None,
            detected_language=None,
            extraction_preview=None,
            last_processed_at=None,
            worker_claimed_by=None,
            worker_claimed_at=None,
            worker_lease_expires_at=None,
            keywords=[],
            change_logs_summary=None,
            change_logs={
                "deleted_changes": [],
                "updated_changes": [],
                "new_changes": [],
            },
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        created = self.get_by_id(db=db, document_id=document_id)
        if created is None:
            raise RuntimeError("Document version was not persisted correctly")
        return created

    def update_folder_many(self, *, db: Session, project_id: str, document_ids: list[str], folder_id: str) -> int:
        now = datetime.now(UTC)
        rows = list(
            db.execute(
                select(DocumentTable)
                .where(DocumentTable.id.in_(document_ids))
                .where(DocumentTable.project_id == project_id)
            ).scalars()
        )
        for row in rows:
            row.folder_id = folder_id
            row.updated_at = now
        db.flush()
        return len(rows)

    def update_folder(self, *, db: Session, document_id: str, folder_id: str) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.folder_id = folder_id
        row.updated_at = datetime.now(UTC)
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)

    def delete_many(self, *, db: Session, project_id: str, document_ids: list[str]) -> int:
        """Bulk delete documents and their embeddings. Returns count of deleted."""
        rows = list(
            db.execute(
                select(DocumentTable)
                .where(DocumentTable.id.in_(document_ids))
                .where(DocumentTable.project_id == project_id)
            ).scalars()
        )
        if not rows:
            return 0
        valid_ids = [row.id for row in rows]
        embeddings_exist = db.execute(text("SELECT to_regclass('langchain_pg_embedding')")).scalar() is not None
        if embeddings_exist:
            for doc_id in valid_ids:
                db.execute(
                    text("DELETE FROM langchain_pg_embedding WHERE cmetadata @> :metadata_filter"),
                    {"metadata_filter": json.dumps({"document_id": doc_id})},
                )
        db.execute(sa_delete(DocumentTable).where(DocumentTable.id.in_(valid_ids)))
        db.flush()
        return len(valid_ids)

    def delete(self, *, db: Session, document_id: str) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        embeddings_exist = db.execute(text("SELECT to_regclass('langchain_pg_embedding')")).scalar() is not None
        if embeddings_exist:
            db.execute(
                text("""
                    DELETE FROM langchain_pg_embedding
                    WHERE cmetadata @> :metadata_filter
                    """),
                {"metadata_filter": json.dumps({"document_id": document_id})}
            )
        if row is None:
            return None
        db.delete(row)
        db.flush()
        return row

    def update_status(self, *, db: Session, document_id: str, status: str) -> DocumentTable | None:
        if status not in DOCUMENT_STATUS_FLOW:
            raise ValueError("Invalid document status")

        now = datetime.now(UTC)
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.status = status
        row.updated_at = now
        if status in {"parsing", "chunking", "ingesting", "summarizing_document", "comparing_changes", "summarizing_changes", "deleting_old_version", "completed", "failed"}:
            row.last_processed_at = now
        # Only clear worker lease on terminal states — keep it during processing
        # so the document stays claimed and isn't double-processed
        if status in {"completed", "failed"}:
            row.worker_claimed_by = None
            row.worker_claimed_at = None
            row.worker_lease_expires_at = None
        if status == "completed":
            row.extracted_page_count = row.extracted_page_count or self._estimate_page_count(size_bytes=row.size_bytes)
            row.detected_language = row.detected_language or self._detect_language(file_name=row.file_name)
            row.extraction_preview = row.extraction_preview or self._build_extraction_preview(row=row)
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)
    
    def update_page_count(self, *, db: Session, document_id: str, page_count: int) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.extracted_page_count = page_count
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)
    
    def update_change_logs(self, *, db: Session, document_id: str, change_logs: dict) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.change_logs = change_logs
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)
    
    def update_change_logs_summary(self, *, db: Session, document_id: str, change_logs_summary: str) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.change_logs_summary = change_logs_summary
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)
    
    def update_summary_and_keywords(
        self,
        *,
        db: Session,
        document_id: str,
        summary: str,
        keywords: list[str],
    ) -> DocumentTable | None:
        row = db.execute(select(DocumentTable).where(DocumentTable.id == document_id)).scalar_one_or_none()
        if row is None:
            return None
        row.extraction_preview = summary
        row.keywords = keywords
        row.updated_at = datetime.now(UTC)
        db.flush()
        return self.get_by_id(db=db, document_id=document_id)
    
    @staticmethod
    def to_document_summary(
        *,
        document: DocumentTable,
        folder_name: str,
        folder_path: str,
    ) -> DocumentCreateResponse:
        return DocumentCreateResponse(
            id=document.id,
            project_id=document.project_id,
            title=document.title,
            file_name=document.file_name,
            folder_id=document.folder_id,
            folder_name=folder_name,
            folder_path=folder_path,
            status=document.status,
            workflow_status=document.workflow_status,
            storage_key=document.storage_key,
            content_type=document.content_type,
            size_bytes=document.size_bytes,
            extracted_page_count=document.extracted_page_count,
            detected_language=document.detected_language,
            extraction_preview=document.extraction_preview,
            last_processed_at=document.last_processed_at,
            worker_claimed_by=document.worker_claimed_by,
            worker_claimed_at=document.worker_claimed_at,
            worker_lease_expires_at=document.worker_lease_expires_at,
            keywords=document.keywords,
            change_logs_summary=document.change_logs_summary,
            change_logs=document.change_logs,
            work_type=document.work_type,
            category=document.category,
            version=document.version,
            original_document_id=document.original_document_id,
            created_by=document.created_by,
            created_at=document.created_at,
            updated_at=document.updated_at,
        )

    @staticmethod
    def _estimate_page_count(*, size_bytes: int | None) -> int:
        if not size_bytes:
            return 1
        return max(1, math.ceil(size_bytes / 50000))

    @staticmethod
    def _detect_language(*, file_name: str) -> str:
        lowered = file_name.lower()
        if any(token in lowered for token in ["kr", "ko", "korean"]):
            return "ko"
        return "en"

    @staticmethod
    def _build_extraction_preview(*, row: DocumentTable) -> str:
        title = row.title.strip() or row.file_name
        return f"Extracted summary placeholder for {title}. Full parsing pipeline will populate structured content here."


    def update_workflow_status(
        self,
        *,
        db: Session,
        document_id: str,
        action: str,
        user_id: str,
        comment: str | None = None,
    ) -> DocumentTable | None:
        doc = db.get(DocumentTable, document_id)
        if doc is None:
            return None
        if doc.status != "completed":
            raise ValueError("Document must be fully processed before workflow actions")
        transitions = WORKFLOW_TRANSITIONS.get(action)
        if not transitions or doc.workflow_status not in transitions:
            raise ValueError(f"Invalid transition: '{action}' from '{doc.workflow_status}'")
        from_status = doc.workflow_status
        to_status = transitions[from_status]
        doc.workflow_status = to_status
        doc.updated_at = datetime.now(UTC)
        approval = DocumentApprovalTable(
            id=f"apr_{uuid.uuid4().hex[:12]}",
            document_id=document_id,
            action=action,
            from_status=from_status,
            to_status=to_status,
            user_id=user_id,
            comment=comment,
            created_at=datetime.now(UTC),
        )
        db.add(approval)
        db.flush()
        return doc

    def list_approvals(
        self,
        *,
        db: Session,
        document_id: str,
    ) -> list[DocumentApprovalTable]:
        stmt = (
            select(DocumentApprovalTable)
            .where(DocumentApprovalTable.document_id == document_id)
            .order_by(DocumentApprovalTable.created_at.desc())
        )
        return list(db.execute(stmt).scalars().all())


document_repository = DocumentRepository()
