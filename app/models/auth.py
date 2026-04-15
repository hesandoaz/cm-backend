from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum


class Role(StrEnum):
    SUPERADMIN = "superadmin"
    ADMIN = "admin"
    PROJECT_MANAGER = "project_manager"
    CM_ENGINEER = "cm_engineer"
    CONTRACTOR = "contractor"
    VIEWER = "viewer"


@dataclass
class User:
    id: str
    name: str
    email: str
    role: Role
    avatar_color: str
    password_hash: str
    is_active: bool
    project_ids: list[str]


@dataclass
class RefreshSession:
    token_id: str
    user_id: str
    expires_at: datetime
    revoked_at: datetime | None = None

    @property
    def is_active(self) -> bool:
        expires_at = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=UTC)
        if self.revoked_at is not None:
            return False
        return expires_at > datetime.now(UTC)


@dataclass
class Tenant:
    id: str
    name: str
    domain: str | None
    status: str
    db_name: str
    created_at: datetime


@dataclass
class Invitation:
    id: str
    email: str
    role: Role
    project_ids: list[str]
    token_hash: str
    invited_by: str
    expires_at: datetime
    created_at: datetime
    accepted_at: datetime | None = None
    accepted_by: str | None = None

    @property
    def is_expired(self) -> bool:
        expires_at = self.expires_at if self.expires_at.tzinfo else self.expires_at.replace(tzinfo=UTC)
        return expires_at <= datetime.now(UTC)

    @property
    def is_accepted(self) -> bool:
        return self.accepted_at is not None
