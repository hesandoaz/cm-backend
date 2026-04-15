from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.models.auth import Role


def validate_email_like(value: str) -> str:
    email = value.strip()
    if "@" not in email:
        raise ValueError("Email must contain @")
    local, domain = email.rsplit("@", 1)
    if not local or not domain or "." not in domain:
        raise ValueError("Email format is invalid")
    return email


class LoginRequest(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return validate_email_like(value)


class TenantLookupRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return validate_email_like(value)


class TenantLookupResponse(BaseModel):
    is_superadmin: bool
    tenant_id: str | None


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class UserProfile(BaseModel):
    id: str
    name: str
    email: str
    role: Role
    avatar_color: str
    is_active: bool
    projects: list[str]
    tenant_id: str | None = None


class LoginResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile


class RefreshResponse(BaseModel):
    access_token: str
    expires_in: int


class UserListResponse(BaseModel):
    users: list[UserProfile]


class UserCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    email: str
    role: Role
    password: str = Field(min_length=8, max_length=128)
    is_active: bool = True

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return validate_email_like(value)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2:
            raise ValueError("Name is too short")
        return name


class UserUpdateRequest(BaseModel):
    role: Role | None = None
    is_active: bool | None = None


class InvitationCreateRequest(BaseModel):
    email: str
    role: Role
    project_ids: list[str] = Field(min_length=1)
    expires_in_hours: int = Field(default=72, ge=1, le=168)

    @field_validator("email")
    @classmethod
    def validate_email(cls, value: str) -> str:
        return validate_email_like(value)


class InvitationCreateResponse(BaseModel):
    invitation_id: str
    invitation_url: str
    email: str
    role: Role
    project_ids: list[str]
    expires_at: datetime


class InvitationSummary(BaseModel):
    id: str
    email: str
    role: Role
    project_ids: list[str]
    invited_by: str
    created_at: datetime
    expires_at: datetime
    accepted_at: datetime | None
    accepted_by: str | None
    status: str


class InvitationListResponse(BaseModel):
    invitations: list[InvitationSummary]


class InvitationStatusResponse(BaseModel):
    email: str
    role: Role
    project_ids: list[str]
    expires_at: datetime
    status: str


class InvitationAcceptRequest(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        name = value.strip()
        if len(name) < 2:
            raise ValueError("Name is too short")
        return name


class InvitationAcceptResponse(BaseModel):
    message: str
    email: str
