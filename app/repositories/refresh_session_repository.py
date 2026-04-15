from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.settings import get_settings
from app.db.models import RefreshTokenTable as CentralRefreshTokenTable
from app.db.session import session_scope
from app.models.auth import RefreshSession


# ---------------------------------------------------------------------------
# Central DB — superadmin refresh tokens
# ---------------------------------------------------------------------------

class RefreshSessionRepository:
    """Manages refresh tokens in the central DB (superadmin only)."""

    def create(self, *, token_id: str, user_id: str) -> RefreshSession:
        settings = get_settings()
        now = datetime.now(UTC)
        expires_at = now + timedelta(days=settings.refresh_token_expire_days)
        with session_scope() as session:
            session.add(
                CentralRefreshTokenTable(
                    token_id=token_id,
                    user_id=user_id,
                    expires_at=expires_at,
                    revoked_at=None,
                    created_at=now,
                )
            )
        return RefreshSession(token_id=token_id, user_id=user_id, expires_at=expires_at, revoked_at=None)

    def get(self, token_id: str) -> RefreshSession | None:
        with session_scope() as session:
            row = session.execute(
                select(CentralRefreshTokenTable).where(CentralRefreshTokenTable.token_id == token_id)
            ).scalar_one_or_none()
            if row is None:
                return None
            return RefreshSession(
                token_id=row.token_id,
                user_id=row.user_id,
                expires_at=row.expires_at,
                revoked_at=row.revoked_at,
            )

    def revoke(self, token_id: str) -> None:
        with session_scope() as session:
            row = session.execute(
                select(CentralRefreshTokenTable).where(CentralRefreshTokenTable.token_id == token_id)
            ).scalar_one_or_none()
            if row is not None:
                row.revoked_at = datetime.now(UTC)


refresh_session_repository = RefreshSessionRepository()


# ---------------------------------------------------------------------------
# Tenant DB — tenant user refresh tokens
# ---------------------------------------------------------------------------

class TenantRefreshSessionRepository:
    """Manages refresh tokens in a tenant DB (all non-superadmin users)."""

    def create(self, db: Session, *, token_id: str, user_id: str) -> RefreshSession:
        from app.db.tenant_models import RefreshTokenTable as TenantRefreshTokenTable  # noqa: PLC0415
        settings = get_settings()
        now = datetime.now(UTC)
        expires_at = now + timedelta(days=settings.refresh_token_expire_days)
        db.add(
            TenantRefreshTokenTable(
                token_id=token_id,
                user_id=user_id,
                expires_at=expires_at,
                revoked_at=None,
                created_at=now,
            )
        )
        db.flush()
        return RefreshSession(token_id=token_id, user_id=user_id, expires_at=expires_at, revoked_at=None)

    def get(self, db: Session, token_id: str) -> RefreshSession | None:
        from app.db.tenant_models import RefreshTokenTable as TenantRefreshTokenTable  # noqa: PLC0415
        row = db.execute(
            select(TenantRefreshTokenTable).where(TenantRefreshTokenTable.token_id == token_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        return RefreshSession(
            token_id=row.token_id,
            user_id=row.user_id,
            expires_at=row.expires_at,
            revoked_at=row.revoked_at,
        )

    def revoke(self, db: Session, token_id: str) -> None:
        from app.db.tenant_models import RefreshTokenTable as TenantRefreshTokenTable  # noqa: PLC0415
        row = db.execute(
            select(TenantRefreshTokenTable).where(TenantRefreshTokenTable.token_id == token_id)
        ).scalar_one_or_none()
        if row is not None:
            row.revoked_at = datetime.now(UTC)
            db.flush()


tenant_refresh_session_repository = TenantRefreshSessionRepository()
