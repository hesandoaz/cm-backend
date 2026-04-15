from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.v1.authz import WorkerServiceClaims, require_worker_service
from app.api.v1.deps import get_tenant_db
from app.repositories.document_repository import document_repository
from app.repositories.project_repository import project_repository
from app.repositories.tenant_repository import tenant_repository
from app.services.notification_service import send_notification
from app.schemas.project import (
    DocumentAccessResponse,
    DocumentCreateResponse,
    DocumentStatusUpdateRequest,
    ProjectDocumentListResponse,
    WorkerDocumentClaimRequest,
    WorkerDocumentClaimResponse,
)
from app.schemas.superadmin import TenantSummary
from app.services.storage_service import StorageError, storage_service

router = APIRouter(prefix="/worker", tags=["worker"])


@router.get("/tenants")
def list_worker_tenants(
    _claims: WorkerServiceClaims = Depends(require_worker_service),
) -> list[TenantSummary]:
    tenants = tenant_repository.list_all()
    return [
        TenantSummary(
            id=t.id,
            name=t.name,
            domain=t.domain,
            status=t.status,
            db_name=t.db_name,
            created_at=t.created_at,
        )
        for t in tenants
        if t.status == "active"
    ]


@router.get("/documents", response_model=ProjectDocumentListResponse)
def list_worker_documents(
    status_filter: str = Query(default="uploaded", alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    _claims: WorkerServiceClaims = Depends(require_worker_service),
    db: Session = Depends(get_tenant_db),
) -> ProjectDocumentListResponse:
    documents = document_repository.list_for_worker(db=db, status=status_filter, limit=limit)
    return ProjectDocumentListResponse(
        documents=[
            document_repository.to_document_summary(document=document, folder_name=folder_name, folder_path=folder_path)
            for document, folder_name, folder_path in documents
        ]
    )


@router.post("/documents/claim", response_model=WorkerDocumentClaimResponse)
def claim_worker_document(
    payload: WorkerDocumentClaimRequest,
    claims: WorkerServiceClaims = Depends(require_worker_service),
    db: Session = Depends(get_tenant_db),
) -> WorkerDocumentClaimResponse:
    claimed = document_repository.claim_next_for_worker(
        db=db,
        status=payload.status,
        worker_name=claims.service_name,
    )
    if claimed is None:
        return WorkerDocumentClaimResponse(claimed=False, document=None)

    document, folder_name, folder_path = claimed

    # For version > 1 documents, resolve the previous version's ID
    # so the worker can run diff analysis
    prev_document_id: str | None = None
    if document.version > 1 and document.original_document_id:
        prev_document_id = document_repository.get_previous_version_id(
            db=db,
            original_document_id=document.original_document_id,
            version=document.version,
        )

    return WorkerDocumentClaimResponse(
        claimed=True,
        document=document_repository.to_document_summary(
            document=document,
            folder_name=folder_name,
            folder_path=folder_path,
        ),
        prev_document_id=prev_document_id,
    )


@router.get("/documents/{document_id}", response_model=DocumentCreateResponse)
def get_worker_document(
    document_id: str,
    _claims: WorkerServiceClaims = Depends(require_worker_service),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    document_with_folder = document_repository.get_with_folder_by_id(db=db, document_id=document_id)
    if document_with_folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    document, folder_name, folder_path = document_with_folder
    return document_repository.to_document_summary(
        document=document,
        folder_name=folder_name,
        folder_path=folder_path,
    )


@router.get("/documents/{document_id}/access", response_model=DocumentAccessResponse)
def get_worker_document_access(
    document_id: str,
    _claims: WorkerServiceClaims = Depends(require_worker_service),
    db: Session = Depends(get_tenant_db),
) -> DocumentAccessResponse:
    document = document_repository.get_by_id(db=db, document_id=document_id)
    if document is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    if not document.storage_key:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Document has no stored file")

    try:
        download_url = storage_service.generate_presigned_get_url(
            object_key=document.storage_key,
            file_name=document.file_name,
            content_disposition="attachment",
        )
        preview_url = storage_service.generate_presigned_get_url(
            object_key=document.storage_key,
            file_name=document.file_name,
            content_disposition="inline",
        )
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    return DocumentAccessResponse(download_url=download_url, preview_url=preview_url)


@router.patch("/documents/{document_id}/status", response_model=DocumentCreateResponse)
def update_worker_document_status(
    document_id: str,
    payload: DocumentStatusUpdateRequest,
    _claims: WorkerServiceClaims = Depends(require_worker_service),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    updated = document_repository.update_status(db=db, document_id=document_id, status=payload.status)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Persist optional metadata from the ingestion pipeline
    if payload.page_count is not None:
        document_repository.update_page_count(db=db, document_id=document_id, page_count=payload.page_count)
    if payload.doc_summary or payload.doc_keywords:
        document_repository.update_summary_and_keywords(
            db=db, document_id=document_id,
            summary=payload.doc_summary or "",
            keywords=payload.doc_keywords or [],
        )
    if payload.change_logs is not None:
        document_repository.update_change_logs(db=db, document_id=document_id, change_logs=payload.change_logs)
    if payload.change_logs_summary is not None:
        document_repository.update_change_logs_summary(db=db, document_id=document_id, change_logs_summary=payload.change_logs_summary)

    # Send notification on document processing completion or failure
    if payload.status in ("completed", "failed"):
        send_notification(
            db=db,
            user_id=updated.created_by,
            type="success" if payload.status == "completed" else "danger",
            title=f"Document {'processed' if payload.status == 'completed' else 'failed'}: {updated.file_name}",
            body="Ready for review." if payload.status == "completed" else "Processing failed. Please re-upload.",
            link=f"/projects/{updated.project_id}/documents/{updated.id}",
        )

    document_with_folder = document_repository.get_with_folder_by_id(db=db, document_id=document_id)
    if document_with_folder is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    document, folder_name, folder_path = document_with_folder
    return document_repository.to_document_summary(
        document=document,
        folder_name=folder_name,
        folder_path=folder_path,
    )
