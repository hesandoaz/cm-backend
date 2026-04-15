from datetime import datetime

from pydantic import BaseModel, Field


class DocumentChangeLogs(BaseModel):
    deleted_changes: list[str] = Field(default_factory=list)
    updated_changes: list[str] = Field(default_factory=list)
    new_changes: list[str] = Field(default_factory=list)


class ProjectSummary(BaseModel):
    id: str
    name: str


class ProjectMember(BaseModel):
    user_id: str
    role: str  # project_manager | cm_engineer | contractor | viewer


class ProjectMemberDetail(BaseModel):
    user_id: str
    name: str
    email: str
    role: str
    avatar_color: str


class ProjectMemberListResponse(BaseModel):
    members: list[ProjectMemberDetail]


class ProjectCreateRequest(BaseModel):
    name: str
    members: list[ProjectMember]
    folders: list["FolderInput"]


class ProjectUpdateRequest(BaseModel):
    name: str
    members: list[ProjectMember]
    folders: list["FolderInput"]


class FolderInput(BaseModel):
    id: str | None = None
    name: str
    path: str
    sort_order: int


class FolderSummary(BaseModel):
    id: str
    name: str
    path: str
    parent_id: str | None
    sort_order: int


class ProjectListResponse(BaseModel):
    projects: list[ProjectSummary]


class ProjectAccessResponse(BaseModel):
    status: str
    project_id: str


class ProjectDetailResponse(BaseModel):
    id: str
    name: str


class ProjectManagementDetailResponse(ProjectDetailResponse):
    members: list[ProjectMember]
    folders: list[FolderSummary]


class ProjectFolderListResponse(BaseModel):
    folders: list[FolderSummary]


class DocumentSummary(BaseModel):
    id: str
    project_id: str
    title: str
    file_name: str
    folder_id: str
    folder_name: str
    folder_path: str
    status: str
    workflow_status: str = "none"
    storage_key: str | None = None
    content_type: str | None = None
    size_bytes: int | None = None
    extracted_page_count: int | None = None
    detected_language: str | None = None
    extraction_preview: str | None = None
    last_processed_at: datetime | None = None
    worker_claimed_by: str | None = None
    worker_claimed_at: datetime | None = None
    worker_lease_expires_at: datetime | None = None
    keywords: list[str] = Field(default_factory=list)
    change_logs_summary: str | None = None
    change_logs: DocumentChangeLogs = Field(default_factory=DocumentChangeLogs)
    work_type: str | None = None
    category: str | None = None
    version: int = 1
    original_document_id: str | None = None
    created_by: str
    created_at: datetime
    updated_at: datetime


class DocumentVersionSummary(BaseModel):
    id: str
    version: int
    file_name: str
    title: str
    status: str
    created_by: str
    created_at: datetime


class DocumentVersionListResponse(BaseModel):
    versions: list[DocumentVersionSummary]


class ProjectDocumentListResponse(BaseModel):
    documents: list[DocumentSummary]


class DocumentCreateRequest(BaseModel):
    folder_id: str
    title: str
    file_name: str


class DocumentStatusUpdateRequest(BaseModel):
    status: str
    page_count: int | None = None
    doc_summary: str | None = None
    doc_keywords: list[str] | None = None
    change_logs: dict | None = None
    change_logs_summary: str | None = None


class DocumentCreateResponse(DocumentSummary):
    pass


class DocumentAccessResponse(BaseModel):
    download_url: str
    preview_url: str


class WorkerDocumentClaimRequest(BaseModel):
    status: str = "uploaded"


class WorkerDocumentClaimResponse(BaseModel):
    claimed: bool
    document: DocumentCreateResponse | None
    prev_document_id: str | None = None


class FolderCreateRequest(BaseModel):
    name: str
    parent_id: str | None = None
    sort_order: int = 0


class FolderUpdateRequest(BaseModel):
    name: str


class DocumentMoveRequest(BaseModel):
    folder_id: str


class BulkMoveRequest(BaseModel):
    document_ids: list[str]
    folder_id: str


class BulkMoveResponse(BaseModel):
    moved_count: int


class BulkDeleteRequest(BaseModel):
    document_ids: list[str]


class BulkDeleteResponse(BaseModel):
    deleted_count: int


# ---------------------------------------------------------------------------
# Document Workflow / Approval
# ---------------------------------------------------------------------------

class WorkflowSubmitRequest(BaseModel):
    comment: str | None = None


class WorkflowActionRequest(BaseModel):
    action: str  # start_review, approve, reject, request_revision, withdraw
    comment: str | None = None


class ApprovalRecord(BaseModel):
    id: str
    document_id: str
    action: str
    from_status: str
    to_status: str
    user_id: str
    comment: str | None
    created_at: datetime


class ApprovalHistoryResponse(BaseModel):
    approvals: list[ApprovalRecord]
