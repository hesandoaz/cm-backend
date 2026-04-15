from datetime import datetime

from pydantic import BaseModel

from app.models.auth import Role


class TenantCreateRequest(BaseModel):
    name: str
    domain: str | None = None


class TenantUpdateRequest(BaseModel):
    name: str | None = None
    domain: str | None = None
    status: str | None = None


class TenantSummary(BaseModel):
    id: str
    name: str
    domain: str | None
    status: str
    db_name: str
    created_at: datetime


class TenantListResponse(BaseModel):
    tenants: list[TenantSummary]


class TenantUserCreateRequest(BaseModel):
    name: str
    email: str
    password: str
    role: Role = Role.ADMIN


class TenantUserResponse(BaseModel):
    id: str
    name: str
    email: str
    role: Role
    is_active: bool


class TenantUserUpdateRequest(BaseModel):
    name: str | None = None
    email: str | None = None
    password: str | None = None
    is_active: bool | None = None


class TenantUserListResponse(BaseModel):
    users: list[TenantUserResponse]
