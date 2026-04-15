from fastapi import APIRouter, Depends, File, Form, HTTPException, Path, Query, Request, UploadFile, status
import os
from sqlalchemy.orm import Session

from app.api.v1.authz import (
    CurrentUserClaims,
    assert_project_access,
    get_current_user_claims,
    require_roles,
)
from app.api.v1.deps import get_tenant_db
from app.models.auth import Role
from app.repositories.document_repository import document_repository
from app.repositories.folder_repository import folder_repository
from app.repositories.project_repository import project_repository
from app.services.storage_service import StorageError, storage_service
from app.schemas.project import (
    ApprovalHistoryResponse,
    ApprovalRecord,
    BulkDeleteRequest,
    BulkDeleteResponse,
    BulkMoveRequest,
    BulkMoveResponse,
    DocumentAccessResponse,
    DocumentCreateRequest,
    DocumentCreateResponse,
    DocumentMoveRequest,
    DocumentStatusUpdateRequest,
    DocumentSummary,
    DocumentVersionListResponse,
    DocumentVersionSummary,
    FolderCreateRequest,
    FolderSummary,
    FolderUpdateRequest,
    ProjectAccessResponse,
    ProjectCreateRequest,
    ProjectDetailResponse,
    ProjectDocumentListResponse,
    ProjectFolderListResponse,
    ProjectListResponse,
    ProjectManagementDetailResponse,
    ProjectMember,
    ProjectMemberDetail,
    ProjectMemberListResponse,
    ProjectSummary,
    ProjectUpdateRequest,
    WorkflowActionRequest,
    WorkflowSubmitRequest,
)
from app.services.notification_service import send_notification

router = APIRouter(prefix="/projects", tags=["projects"])


@router.get("", response_model=ProjectListResponse)
def list_projects(
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectListResponse:
    if claims.role in (Role.ADMIN, Role.SUPERADMIN):
        rows = project_repository.list_all(db=db)
    else:
        rows = project_repository.list_by_user(db=db, user_id=claims.user_id)
    return ProjectListResponse(projects=[ProjectSummary(id=row.id, name=row.name) for row in rows])


@router.get("/{project_id}/members", response_model=ProjectMemberListResponse)
def list_project_members(
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectMemberListResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    rows = project_repository.get_members_with_details(db=db, project_id=project_id)
    return ProjectMemberListResponse(
        members=[ProjectMemberDetail(**r) for r in rows]
    )


@router.post("", response_model=ProjectSummary, status_code=status.HTTP_201_CREATED)
def create_project(
    payload: ProjectCreateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> ProjectSummary:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Project name is required")
    if not payload.members:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one project member is required")
    if not payload.folders:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one folder is required")

    members = [(m.user_id, m.role) for m in payload.members]
    project = project_repository.create(db=db, name=name, members=members)
    folder_repository.create_many_for_project(
        db=db,
        project_id=project.id,
        folders=[
            {
                "name": folder.name.strip(),
                "path": folder.path.strip(),
                "sort_order": folder.sort_order,
            }
            for folder in payload.folders
        ],
    )
    return ProjectSummary(id=project.id, name=project.name)


@router.get("/{project_id}/management", response_model=ProjectManagementDetailResponse)
def get_project_management_detail(
    project_id: str,
    _claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> ProjectManagementDetailResponse:
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    raw_members = project_repository.get_members(db=db, project_id=project.id)
    return ProjectManagementDetailResponse(
        id=project.id,
        name=project.name,
        members=[ProjectMember(user_id=uid, role=role) for uid, role in raw_members],
        folders=[
            FolderSummary(
                id=folder.id,
                name=folder.name,
                path=folder.path,
                parent_id=folder.parent_id,
                sort_order=folder.sort_order,
            )
            for folder in folder_repository.list_by_project_id(db=db, project_id=project.id)
        ],
    )


@router.patch("/{project_id}", response_model=ProjectManagementDetailResponse)
def update_project(
    project_id: str,
    payload: ProjectUpdateRequest,
    _claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> ProjectManagementDetailResponse:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Project name is required")
    if not payload.folders:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="At least one folder is required")

    try:
        members = [(m.user_id, m.role) for m in payload.members]
        project = project_repository.update(
            db=db,
            project_id=project_id,
            name=name,
            members=members,
        )
        folder_repository.upsert_many_for_project(
            db=db,
            project_id=project_id,
            folders=[
                {
                    "id": folder.id,
                    "name": folder.name.strip(),
                    "path": folder.path.strip(),
                    "sort_order": folder.sort_order,
                }
                for folder in payload.folders
            ],
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    raw_members = project_repository.get_members(db=db, project_id=project.id)
    return ProjectManagementDetailResponse(
        id=project.id,
        name=project.name,
        members=[ProjectMember(user_id=uid, role=role) for uid, role in raw_members],
        folders=[
            FolderSummary(
                id=folder.id,
                name=folder.name,
                path=folder.path,
                parent_id=folder.parent_id,
                sort_order=folder.sort_order,
            )
            for folder in folder_repository.list_by_project_id(db=db, project_id=project.id)
        ],
    )


@router.delete("/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(
    project_id: str,
    _claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> None:
    deleted = project_repository.delete(db=db, project_id=project_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")


@router.get("/{project_id}", response_model=ProjectDetailResponse)
def get_project(
    project_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectDetailResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")
    return ProjectDetailResponse(id=project.id, name=project.name)


@router.get("/{project_id}/access-check", response_model=ProjectAccessResponse)
def access_check(
    project_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectAccessResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    return ProjectAccessResponse(status="ok", project_id=project_id)


@router.get("/{project_id}/folders", response_model=ProjectFolderListResponse)
def list_project_folders(
    project_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectFolderListResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    return ProjectFolderListResponse(
        folders=[
            FolderSummary(
                id=folder.id,
                name=folder.name,
                path=folder.path,
                parent_id=folder.parent_id,
                sort_order=folder.sort_order,
            )
            for folder in folders
        ]
    )


@router.post("/{project_id}/folders", response_model=FolderSummary, status_code=status.HTTP_201_CREATED)
def create_project_folder(
    project_id: str,
    payload: FolderCreateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> FolderSummary:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    try:
        folder = folder_repository.create_one(
            db=db,
            project_id=project_id,
            name=payload.name.strip(),
            parent_id=payload.parent_id,
            sort_order=payload.sort_order,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return FolderSummary(
        id=folder.id,
        name=folder.name,
        path=folder.path,
        parent_id=folder.parent_id,
        sort_order=folder.sort_order,
    )


@router.patch("/{project_id}/folders/{folder_id}", response_model=FolderSummary)
def rename_project_folder(
    project_id: str,
    folder_id: str,
    payload: FolderUpdateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> FolderSummary:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    folder = folder_repository.get_by_id(db=db, folder_id=folder_id)
    if folder is None or folder.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")

    updated = folder_repository.rename(db=db, folder_id=folder_id, name=payload.name.strip())
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")

    return FolderSummary(
        id=updated.id,
        name=updated.name,
        path=updated.path,
        parent_id=updated.parent_id,
        sort_order=updated.sort_order,
    )


@router.delete("/{project_id}/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_folder(
    project_id: str,
    folder_id: str,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> None:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    folder = folder_repository.get_by_id(db=db, folder_id=folder_id)
    if folder is None or folder.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")

    try:
        deleted = folder_repository.delete_one(db=db, folder_id=folder_id)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if deleted is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Folder not found")


@router.get("/{project_id}/documents", response_model=ProjectDocumentListResponse)
def list_project_documents(
    project_id: str,
    folder_id: str | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    search: str | None = Query(default=None),
    work_type: str | None = Query(default=None),
    category: str | None = Query(default=None),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ProjectDocumentListResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    if folder_id and not document_repository.folder_belongs_to_project(db=db, folder_id=folder_id, project_id=project_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Folder does not belong to this project")

    documents = document_repository.list_by_project_id(
        db=db,
        project_id=project_id,
        folder_id=folder_id,
        status=status_filter,
        search=search,
        work_type=work_type,
        category=category,
    )
    return ProjectDocumentListResponse(
        documents=[
            DocumentSummary(
                id=document.id,
                project_id=project_id,
                title=document.title,
                file_name=document.file_name,
                folder_id=document.folder_id,
                folder_name=folder_name,
                folder_path=folder_path,
                status=document.status,
                storage_key=document.storage_key,
                content_type=document.content_type,
                size_bytes=document.size_bytes,
                extracted_page_count=document.extracted_page_count,
                detected_language=document.detected_language,
                extraction_preview=document.extraction_preview,
                last_processed_at=document.last_processed_at,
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
            for document, folder_name, folder_path in documents
        ]
    )


@router.get("/{project_id}/documents/{document_id}", response_model=DocumentCreateResponse)
def get_project_document_detail(
    project_id: str,
    document_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    document = document_repository.get_by_id(db=db, document_id=document_id)
    if document is None or document.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map[document.folder_id]
    return DocumentCreateResponse(
        id=document.id,
        project_id=project_id,
        title=document.title,
        file_name=document.file_name,
        folder_id=document.folder_id,
        folder_name=folder.name,
        folder_path=folder.path,
        status=document.status,
        storage_key=document.storage_key,
        content_type=document.content_type,
        size_bytes=document.size_bytes,
        extracted_page_count=document.extracted_page_count,
        detected_language=document.detected_language,
        extraction_preview=document.extraction_preview,
        last_processed_at=document.last_processed_at,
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


@router.get("/{project_id}/documents/{document_id}/access", response_model=DocumentAccessResponse)
def get_project_document_access(
    project_id: str,
    document_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentAccessResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    document = document_repository.get_by_id(db=db, document_id=document_id)
    if document is None or document.project_id != project_id:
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

    return DocumentAccessResponse(
        download_url=download_url,
        preview_url=preview_url,
    )


@router.delete("/{project_id}/documents/{document_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project_document(
    project_id: str,
    document_id: str,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> None:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    document = document_repository.get_by_id(db=db, document_id=document_id)
    if document is None or document.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    if document.storage_key:
        try:
            storage_service.delete_object(object_key=document.storage_key)
        except StorageError:
            pass  # Proceed with DB deletion even if S3 fails

    deleted = document_repository.delete(db=db, document_id=document_id)
    if deleted is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")


@router.post("/{project_id}/documents/bulk-delete", response_model=BulkDeleteResponse)
def bulk_delete_project_documents(
    project_id: str,
    payload: BulkDeleteRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> BulkDeleteResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    if not payload.document_ids:
        return BulkDeleteResponse(deleted_count=0)

    # Delete S3 objects for documents that have storage keys
    docs = [
        document_repository.get_by_id(db=db, document_id=doc_id)
        for doc_id in payload.document_ids
    ]
    for doc in docs:
        if doc and doc.project_id == project_id and doc.storage_key:
            try:
                storage_service.delete_object(object_key=doc.storage_key)
            except StorageError:
                pass

    deleted_count = document_repository.delete_many(
        db=db,
        project_id=project_id,
        document_ids=payload.document_ids,
    )
    return BulkDeleteResponse(deleted_count=deleted_count)


@router.post("/{project_id}/documents/bulk-move", response_model=BulkMoveResponse)
def bulk_move_project_documents(
    project_id: str,
    payload: BulkMoveRequest,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> BulkMoveResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    if not payload.document_ids:
        return BulkMoveResponse(moved_count=0)

    if not document_repository.folder_belongs_to_project(db=db, folder_id=payload.folder_id, project_id=project_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Target folder does not belong to this project")

    moved_count = document_repository.update_folder_many(
        db=db,
        project_id=project_id,
        document_ids=payload.document_ids,
        folder_id=payload.folder_id,
    )
    return BulkMoveResponse(moved_count=moved_count)


@router.patch("/{project_id}/documents/{document_id}/folder", response_model=DocumentCreateResponse)
def move_project_document(
    project_id: str,
    document_id: str,
    payload: DocumentMoveRequest,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    document = document_repository.get_by_id(db=db, document_id=document_id)
    if document is None or document.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    if not document_repository.folder_belongs_to_project(db=db, folder_id=payload.folder_id, project_id=project_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Target folder does not belong to this project")

    updated = document_repository.update_folder(db=db, document_id=document_id, folder_id=payload.folder_id)
    if updated is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map[updated.folder_id]
    return document_repository.to_document_summary(
        document=updated,
        folder_name=folder.name,
        folder_path=folder.path,
    )


@router.post("/{project_id}/documents", response_model=DocumentCreateResponse, status_code=status.HTTP_201_CREATED)
def create_project_document(
    project_id: str,
    payload: DocumentCreateRequest,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    if not document_repository.folder_belongs_to_project(db=db, folder_id=payload.folder_id, project_id=project_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Folder does not belong to this project")

    created = document_repository.create(
        db=db,
        project_id=project_id,
        folder_id=payload.folder_id,
        title=payload.title.strip(),
        file_name=payload.file_name.strip(),
        status="draft",
        storage_key=None,
        content_type=None,
        size_bytes=None,
        created_by=claims.user_id,
    )
    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map[created.folder_id]
    return DocumentCreateResponse(
        id=created.id,
        project_id=project_id,
        title=created.title,
        file_name=created.file_name,
        folder_id=created.folder_id,
        folder_name=folder.name,
        folder_path=folder.path,
        status=created.status,
        storage_key=created.storage_key,
        content_type=created.content_type,
        size_bytes=created.size_bytes,
        extracted_page_count=created.extracted_page_count,
        detected_language=created.detected_language,
        extraction_preview=created.extraction_preview,
        last_processed_at=created.last_processed_at,
        keywords=created.keywords,
        change_logs_summary=created.change_logs_summary,
        change_logs=created.change_logs,
        work_type=created.work_type,
        category=created.category,
        version=created.version,
        original_document_id=created.original_document_id,
        created_by=created.created_by,
        created_at=created.created_at,
        updated_at=created.updated_at,
    )


@router.patch("/{project_id}/documents/{document_id}/status", response_model=DocumentCreateResponse)
def update_project_document_status(
    project_id: str,
    document_id: str,
    payload: DocumentStatusUpdateRequest,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    try:
        updated = document_repository.update_status(db=db, document_id=document_id, status=payload.status)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    if updated is None or updated.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map[updated.folder_id]
    return DocumentCreateResponse(
        id=updated.id,
        project_id=project_id,
        title=updated.title,
        file_name=updated.file_name,
        folder_id=updated.folder_id,
        folder_name=folder.name,
        folder_path=folder.path,
        status=updated.status,
        storage_key=updated.storage_key,
        content_type=updated.content_type,
        size_bytes=updated.size_bytes,
        extracted_page_count=updated.extracted_page_count,
        detected_language=updated.detected_language,
        extraction_preview=updated.extraction_preview,
        last_processed_at=updated.last_processed_at,
        keywords=updated.keywords,
        change_logs_summary=updated.change_logs_summary,
        change_logs=updated.change_logs,
        work_type=updated.work_type,
        category=updated.category,
        version=updated.version,
        original_document_id=updated.original_document_id,
        created_by=updated.created_by,
        created_at=updated.created_at,
        updated_at=updated.updated_at,
    )


@router.post(
    "/{project_id}/documents/upload",
    response_model=DocumentCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_project_document(
    project_id: str,
    request: Request,
    folder_id: str = Form(...),
    title: str = Form(...),
    file: UploadFile = File(...),
    work_type: str | None = Form(default=None),
    category: str | None = Form(default=None),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:

    _ALLOWED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".hwp", ".hwpx"}
    _ext = os.path.splitext(file.filename or "")[1].lower()
    if _ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{_ext}'. Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}",
        )

    assert_project_access(project_id=project_id, claims=claims, db=db)
    project = project_repository.get_by_id(db=db, project_id=project_id)
    if project is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map.get(folder_id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Folder does not belong to this project")

    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty")

    tenant_id: str = request.state.tenant_id
    
    try:
        storage_key = storage_service.upload_bytes(
            tenant_id=tenant_id,
            project_id=project_id,
            folder_path=folder.path,
            file_name=file.filename or "upload.bin",
            content_type=file.content_type or "application/octet-stream",
            payload=payload,
        )
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    created = document_repository.create(
        db=db,
        project_id=project_id,
        folder_id=folder_id,
        title=title.strip(),
        file_name=(file.filename or "upload.bin").strip(),
        status="uploaded",
        storage_key=storage_key,
        content_type=file.content_type or "application/octet-stream",
        size_bytes=len(payload),
        created_by=claims.user_id,
        work_type=work_type,
        category=category,
    )

    # Ingestion is handled asynchronously by the worker service
    return DocumentCreateResponse(
        id=created.id,
        project_id=project_id,
        title=created.title,
        file_name=created.file_name,
        folder_id=created.folder_id,
        folder_name=folder.name,
        folder_path=folder.path,
        status=created.status,
        storage_key=created.storage_key,
        content_type=created.content_type,
        size_bytes=created.size_bytes,
        extracted_page_count=created.extracted_page_count,
        detected_language=created.detected_language,
        extraction_preview=created.extraction_preview,
        last_processed_at=created.last_processed_at,
        keywords=created.keywords,
        change_logs_summary=created.change_logs_summary,
        change_logs=created.change_logs,
        work_type=created.work_type,
        category=created.category,
        version=created.version,
        original_document_id=created.original_document_id,
        created_by=created.created_by,
        created_at=created.created_at,
        updated_at=created.updated_at,
    )


# ---------------------------------------------------------------------------
# Document version endpoints
# ---------------------------------------------------------------------------

@router.get("/{project_id}/documents/{document_id}/versions", response_model=DocumentVersionListResponse)
def list_document_versions(
    project_id: str,
    document_id: str,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentVersionListResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    doc = document_repository.get_by_id(db=db, document_id=document_id)
    if doc is None or doc.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Resolve the root document id (version 1 is the canonical id)
    root_id = doc.original_document_id if doc.original_document_id else doc.id
    versions = document_repository.list_versions(db=db, original_document_id=root_id)

    return DocumentVersionListResponse(
        versions=[
            DocumentVersionSummary(
                id=v.id,
                version=v.version,
                file_name=v.file_name,
                title=v.title,
                status=v.status,
                created_by=v.created_by,
                created_at=v.created_at,
            )
            for v in versions
        ]
    )


@router.post(
    "/{project_id}/documents/{document_id}/versions",
    response_model=DocumentCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document_version(
    project_id: str,
    document_id: str,
    request: Request,
    title: str = Form(...),
    file: UploadFile = File(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    
    _ALLOWED_EXTENSIONS = {".pdf", ".docx", ".pptx", ".hwp", ".hwpx"}
    _ext = os.path.splitext(file.filename or "")[1].lower()
    if _ext not in _ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{_ext}'. Allowed: {', '.join(sorted(_ALLOWED_EXTENSIONS))}",
        )

    assert_project_access(project_id=project_id, claims=claims, db=db)

    original_doc = document_repository.get_by_id(db=db, document_id=document_id)
    if original_doc is None or original_doc.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    # Always use the root document id as the family key
    root_id = original_doc.original_document_id if original_doc.original_document_id else original_doc.id

    folders = folder_repository.list_by_project_id(db=db, project_id=project_id)
    folder_map = {folder.id: folder for folder in folders}
    folder = folder_map.get(original_doc.folder_id)
    if folder is None:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Original document folder not found")

    payload = await file.read()
    if not payload:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty")

    tenant_id: str = request.state.tenant_id

    try:
        storage_key = storage_service.upload_bytes(
            tenant_id=tenant_id,
            project_id=project_id,
            folder_path=folder.path,
            file_name=file.filename or "upload.bin",
            content_type=file.content_type or "application/octet-stream",
            payload=payload,
        )
    except StorageError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    created = document_repository.create_new_version(
        db=db,
        original_document_id=root_id,
        project_id=project_id,
        folder_id=original_doc.folder_id,
        title=title.strip(),
        file_name=(file.filename or "upload.bin").strip(),
        storage_key=storage_key,
        content_type=file.content_type or "application/octet-stream",
        size_bytes=len(payload),
        created_by=claims.user_id,
    )

    # Ingestion is handled asynchronously by the worker service
    return DocumentCreateResponse(
        id=created.id,
        project_id=project_id,
        title=created.title,
        file_name=created.file_name,
        folder_id=created.folder_id,
        folder_name=folder.name,
        folder_path=folder.path,
        status=created.status,
        storage_key=created.storage_key,
        content_type=created.content_type,
        size_bytes=created.size_bytes,
        version=created.version,
        original_document_id=created.original_document_id,
        extracted_page_count=created.extracted_page_count,
        detected_language=created.detected_language,
        extraction_preview=created.extraction_preview,
        last_processed_at=created.last_processed_at,
        keywords=created.keywords,
        change_logs_summary=created.change_logs_summary,
        change_logs=created.change_logs,
        work_type=created.work_type,
        category=created.category,
        created_by=created.created_by,
        created_at=created.created_at,
        updated_at=created.updated_at,
    )


# ---------------------------------------------------------------------------
# Document Workflow / Approval endpoints
# ---------------------------------------------------------------------------

REVIEWER_ACTIONS = {"start_review", "approve", "reject", "request_revision"}


@router.post("/{project_id}/documents/{document_id}/submit-for-review", response_model=DocumentCreateResponse)
def submit_for_review(
    project_id: str = Path(...),
    document_id: str = Path(...),
    payload: WorkflowSubmitRequest = WorkflowSubmitRequest(),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    doc_with_folder = document_repository.get_with_folder_by_id(db=db, document_id=document_id)
    if doc_with_folder is None or doc_with_folder[0].project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    try:
        updated = document_repository.update_workflow_status(
            db=db, document_id=document_id, action="submit",
            user_id=claims.user_id, comment=payload.comment,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    # Notify project admins
    members = project_repository.get_members(db=db, project_id=project_id)
    for member_id, member_role in members:
        if member_role in ("admin", "cm_engineer") and member_id != claims.user_id:
            send_notification(
                db=db, user_id=member_id, type="info",
                title=f"Review requested: {updated.title}",
                body=payload.comment or "A document has been submitted for review.",
                link=f"/projects/{project_id}/documents/{document_id}",
            )
    _, folder_name, folder_path = doc_with_folder
    return document_repository.to_document_summary(document=updated, folder_name=folder_name, folder_path=folder_path)


@router.patch("/{project_id}/documents/{document_id}/workflow", response_model=DocumentCreateResponse)
def workflow_action(
    project_id: str = Path(...),
    document_id: str = Path(...),
    payload: WorkflowActionRequest = ...,
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DocumentCreateResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    # Reviewer actions require admin or cm_engineer role
    if payload.action in REVIEWER_ACTIONS and claims.role not in (Role.ADMIN, Role.SUPERADMIN, Role.CM_ENGINEER):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions for this action")
    doc_with_folder = document_repository.get_with_folder_by_id(db=db, document_id=document_id)
    if doc_with_folder is None or doc_with_folder[0].project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    try:
        updated = document_repository.update_workflow_status(
            db=db, document_id=document_id, action=payload.action,
            user_id=claims.user_id, comment=payload.comment,
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    # Notify document author on reviewer actions
    if payload.action in ("approve", "reject", "request_revision") and updated.created_by != claims.user_id:
        action_labels = {"approve": "approved", "reject": "rejected", "request_revision": "revision requested"}
        send_notification(
            db=db, user_id=updated.created_by,
            type="success" if payload.action == "approve" else "warning",
            title=f"Document {action_labels[payload.action]}: {updated.title}",
            body=payload.comment,
            link=f"/projects/{project_id}/documents/{document_id}",
        )
    _, folder_name, folder_path = doc_with_folder
    return document_repository.to_document_summary(document=updated, folder_name=folder_name, folder_path=folder_path)


@router.get("/{project_id}/documents/{document_id}/approvals", response_model=ApprovalHistoryResponse)
def get_approval_history(
    project_id: str = Path(...),
    document_id: str = Path(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> ApprovalHistoryResponse:
    assert_project_access(project_id=project_id, claims=claims, db=db)
    doc = document_repository.get_by_id(db=db, document_id=document_id)
    if doc is None or doc.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    rows = document_repository.list_approvals(db=db, document_id=document_id)
    return ApprovalHistoryResponse(
        approvals=[
            ApprovalRecord(
                id=r.id, document_id=r.document_id, action=r.action,
                from_status=r.from_status, to_status=r.to_status,
                user_id=r.user_id, comment=r.comment, created_at=r.created_at,
            )
            for r in rows
        ]
    )
