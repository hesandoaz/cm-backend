from collections.abc import Generator
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.db.tenant_session import tenant_session_scope
from app.services.ai.chat_service import build_chat_model
from app.services.ai.checkpointer_service import TenantSaver

security = HTTPBearer(auto_error=False)


def get_bearer_token(credentials: HTTPAuthorizationCredentials | None = Depends(security)) -> str:
    if not credentials or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing bearer token")
    return credentials.credentials


def get_tenant_db(request: Request) -> Generator[Session, None, None]:
    tenant_db_name: str | None = getattr(request.state, "tenant_db_name", None)
    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context not available. Ensure X-Tenant-ID header is provided.",
        )
    with tenant_session_scope(tenant_db_name) as session:
        yield session


async def get_chat_model(request: Request):
    tenant_db_name: str | None = getattr(request.state, "tenant_db_name", None)
    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context not available. Ensure X-Tenant-ID header is provided.",
        )
    return await build_chat_model(tenant_db_name)


async def get_tenant_name(request: Request):
    tenant_db_name: str | None = getattr(request.state, "tenant_db_name", None)
    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context not available. Ensure X-Tenant-ID header is provided.",
        )
    return tenant_db_name


async def get_checkpointer(request: Request):
    tenant_db_name: str | None = getattr(request.state, "tenant_db_name", None)
    if not tenant_db_name:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Tenant context not available. Ensure X-Tenant-ID header is provided.",
        )
    return await TenantSaver.create(tenant_db_name)