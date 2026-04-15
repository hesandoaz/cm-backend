from uuid import UUID

from collections.abc import Callable

from fastapi import Depends, Header, HTTPException, Path, Query, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.v1.deps import get_bearer_token, get_tenant_db
from app.core.security import TokenError, decode_token
from app.core.settings import get_settings
from app.models.auth import Role
from app.db.tenant_models import ChatTable, DocumentTable
from app.repositories.chat_repository import chat_repository
from app.repositories.document_repository import document_repository

class CurrentUserClaims(BaseModel):
    user_id: str
    role: Role
    project_ids: list[str]
    tenant_id: str | None = None


class WorkerServiceClaims(BaseModel):
    service_name: str


def get_current_user_claims(access_token: str = Depends(get_bearer_token)) -> CurrentUserClaims:
    try:
        payload = decode_token(access_token, expected_type="access")
    except TokenError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    role = payload.get("role")
    project_ids = payload.get("project_ids") or []
    tenant_id = payload.get("tenant_id")
    try:
        role_value = Role(role)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid role in token") from exc

    return CurrentUserClaims(
        user_id=payload["sub"],
        role=role_value,
        project_ids=project_ids,
        tenant_id=tenant_id,
    )


def require_roles(*allowed_roles: Role) -> Callable[[CurrentUserClaims], CurrentUserClaims]:
    def dependency(claims: CurrentUserClaims = Depends(get_current_user_claims)) -> CurrentUserClaims:
        if claims.role not in allowed_roles:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
        return claims

    return dependency


def require_superadmin(claims: CurrentUserClaims = Depends(get_current_user_claims)) -> CurrentUserClaims:
    if claims.role != Role.SUPERADMIN:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Superadmin access required")
    return claims


def assert_project_access(
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> None:
    if claims.role == Role.ADMIN:
        return
    if claims.role == Role.SUPERADMIN:
        return

    # Runtime lookup in tenant DB
    from app.db.tenant_models import ProjectMemberTable
    from sqlalchemy import select
    row = db.execute(
        select(ProjectMemberTable.id)
        .where(ProjectMemberTable.project_id == project_id)
        .where(ProjectMemberTable.user_id == claims.user_id)
    ).first()
    if row is None:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")


def enforce_project_access_query(
    project_id: str = Query(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> CurrentUserClaims:
    if claims.role not in (Role.ADMIN, Role.SUPERADMIN):
        from app.db.tenant_models import ProjectMemberTable
        from sqlalchemy import select
        row = db.execute(
            select(ProjectMemberTable.id)
            .where(ProjectMemberTable.project_id == project_id)
            .where(ProjectMemberTable.user_id == claims.user_id)
        ).first()
        if row is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")
    return claims


def enforce_project_access_path(
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> CurrentUserClaims:
    if claims.role not in (Role.ADMIN, Role.SUPERADMIN):
        from app.db.tenant_models import ProjectMemberTable
        from sqlalchemy import select
        row = db.execute(
            select(ProjectMemberTable.id)
            .where(ProjectMemberTable.project_id == project_id)
            .where(ProjectMemberTable.user_id == claims.user_id)
        ).first()
        if row is None:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")
    return claims


def require_worker_service(
    x_worker_token: str = Header(default="", alias="X-Worker-Token"),
) -> WorkerServiceClaims:
    settings = get_settings()
    if not settings.worker_service_token or x_worker_token != settings.worker_service_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid worker service token")
    return WorkerServiceClaims(service_name="ai-worker")

def notAdmin(claims: CurrentUserClaims):
    return claims.role != Role.SUPERADMIN and claims.role != Role.ADMIN

def assert_base_chat_access(thread_id: UUID, db: Session, claims: CurrentUserClaims):
    
    row = chat_repository.get_by_thread_id(thread_id=thread_id, db=db)
    
    if row is None:
        return 'N'

    if row.user_id != claims.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chat access denied")
    
    if notAdmin(claims) and row.project_id and row.project_id not in claims.project_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")
    
    if notAdmin(claims) and row.document and  row.document.project_id not in claims.project_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Document access denied")

    if row.project_id:
        return 'P'
    
    if row.document:
        return 'D'
    
    return 'M'

def assert_project_chat_access(thread_id: UUID = Path(...), project_id: str = Path(...), claims: CurrentUserClaims = Depends(get_current_user_claims), db: Session = Depends(get_tenant_db)):
    
    if not db:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant DB not found")
    
    base_response = assert_base_chat_access(thread_id, db, claims)

    if base_response == 'N':

        if notAdmin(claims) and project_id not in claims.project_ids:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")

        chat_repository.create_thread(thread_id=thread_id, user_id=claims.user_id, project_id=project_id, db=db)
        return claims
    
    elif base_response in ('P', 'M', 'D'):
        return claims

    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chat access denied")

def get_document(document_id: str,  db: Session):
        
    row = document_repository.get_by_id(document_id=document_id, db=db)
    
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    
    return row

def assert_document_chat_access(thread_id: UUID = Path(...), document_id: str = Path(...), claims: CurrentUserClaims = Depends(get_current_user_claims), db: Session = Depends(get_tenant_db)):

    if not db:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant DB not found")

    base_response = assert_base_chat_access(thread_id, db, claims)
    if base_response == 'N':

        if notAdmin(claims):
            document = get_document(document_id, db)

            if document.project_id not in claims.project_ids:
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Project access denied")

        chat_repository.create_thread(thread_id=thread_id, user_id=claims.user_id, document_id=document_id, db=db)
        return claims

    elif base_response in ('D', 'M', 'P'):
        return claims

    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chat access denied")

def assert_chat_read_access(thread_id: UUID = Path(...), claims: CurrentUserClaims = Depends(get_current_user_claims), db: Session = Depends(get_tenant_db)):
    """Read-only access check — does NOT create the thread if it doesn't exist."""
    if not db:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant DB not found")

    row = chat_repository.get_by_thread_id(thread_id=thread_id, db=db)
    if row is None:
        # Thread doesn't exist yet — that's OK for read operations (return empty)
        return claims
    if row.user_id != claims.user_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chat access denied")
    return claims


def assert_main_chat_access(thread_id: UUID = Path(...), claims: CurrentUserClaims = Depends(get_current_user_claims), db: Session = Depends(get_tenant_db)):
    
    if not db:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant DB not found")
    
    base_response = assert_base_chat_access(thread_id, db, claims)
    if base_response == 'N':
        chat_repository.create_thread(thread_id=thread_id, user_id=claims.user_id, db=db)
        return claims
    
    elif base_response == 'M':
        return claims
    
    else:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Chat access denied")
