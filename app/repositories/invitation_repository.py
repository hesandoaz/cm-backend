import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.auth import Invitation, Role


class InvitationRepository:
    """Manages invitations in a tenant DB. All methods require an injected db session."""

    @staticmethod
    def _to_domain(row) -> Invitation:
        return Invitation(
            id=row.id,
            email=row.email,
            role=Role(row.role),
            project_ids=list(row.project_ids or []),
            token_hash=row.token_hash,
            invited_by=row.invited_by,
            expires_at=row.expires_at,
            created_at=row.created_at,
            accepted_at=row.accepted_at,
            accepted_by=row.accepted_by,
        )

    def create(
        self,
        db: Session,
        *,
        email: str,
        role: Role,
        project_ids: list[str],
        invited_by: str,
        expires_in_hours: int,
    ) -> tuple[str, Invitation]:
        from app.db.tenant_models import InvitationTable  # noqa: PLC0415
        raw_token = secrets.token_urlsafe(32)
        token_hash = self._hash_token(raw_token)
        now = datetime.now(UTC)
        expires_at = now + timedelta(hours=expires_in_hours)
        invitation_id = f"inv_{uuid.uuid4().hex[:12]}"
        row = InvitationTable(
            id=invitation_id,
            email=email,
            role=role.value,
            project_ids=project_ids,
            token_hash=token_hash,
            invited_by=invited_by,
            expires_at=expires_at,
            created_at=now,
            accepted_at=None,
            accepted_by=None,
        )
        db.add(row)
        db.flush()
        invitation = Invitation(
            id=invitation_id,
            email=email,
            role=role,
            project_ids=project_ids,
            token_hash=token_hash,
            invited_by=invited_by,
            expires_at=expires_at,
            created_at=now,
            accepted_at=None,
            accepted_by=None,
        )
        return raw_token, invitation

    def get_by_token(self, db: Session, raw_token: str) -> Invitation | None:
        from app.db.tenant_models import InvitationTable  # noqa: PLC0415
        token_hash = self._hash_token(raw_token)
        row = db.execute(
            select(InvitationTable).where(InvitationTable.token_hash == token_hash)
        ).scalar_one_or_none()
        return self._to_domain(row) if row else None

    def list_invitations(self, db: Session) -> list[Invitation]:
        from app.db.tenant_models import InvitationTable  # noqa: PLC0415
        rows = list(
            db.execute(
                select(InvitationTable).order_by(InvitationTable.created_at.desc())
            ).scalars()
        )
        return [self._to_domain(r) for r in rows]

    def mark_accepted(self, db: Session, raw_token: str, *, accepted_by: str) -> Invitation | None:
        from app.db.tenant_models import InvitationTable  # noqa: PLC0415
        token_hash = self._hash_token(raw_token)
        row = db.execute(
            select(InvitationTable).where(InvitationTable.token_hash == token_hash)
        ).scalar_one_or_none()
        if row is None:
            return None
        row.accepted_at = datetime.now(UTC)
        row.accepted_by = accepted_by
        db.flush()
        return self._to_domain(row)

    @staticmethod
    def _hash_token(raw_token: str) -> str:
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


invitation_repository = InvitationRepository()
