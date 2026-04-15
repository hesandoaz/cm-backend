import hashlib
import uuid
from datetime import UTC, datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.security import hash_password
from app.db.models import RefreshTokenTable, UserTable as CentralUserTable
from app.db.session import session_scope
from app.models.auth import Role, User


def _avatar_color_for(email: str) -> str:
    palette = ["#2563EB", "#0F766E", "#9333EA", "#B45309", "#BE123C", "#0891B2"]
    digest = hashlib.sha256(email.encode("utf-8")).digest()
    return palette[digest[0] % len(palette)]


def _central_row_to_domain(row: CentralUserTable) -> User:
    return User(
        id=row.id,
        name=row.name,
        email=row.email,
        role=Role(row.role),
        avatar_color=row.avatar_color,
        password_hash=row.password_hash,
        is_active=row.is_active,
        project_ids=[],
    )


# ---------------------------------------------------------------------------
# Central DB repository — superadmin user only
# ---------------------------------------------------------------------------

class UserRepository:
    """Queries the central DB. Only the superadmin user lives here."""

    def get_by_email(self, email: str) -> User | None:
        with session_scope() as session:
            row = session.execute(
                select(CentralUserTable).where(CentralUserTable.email == email)
            ).scalar_one_or_none()
            return _central_row_to_domain(row) if row else None

    def get_by_id(self, user_id: str) -> User | None:
        with session_scope() as session:
            row = session.execute(
                select(CentralUserTable).where(CentralUserTable.id == user_id)
            ).scalar_one_or_none()
            return _central_row_to_domain(row) if row else None


user_repository = UserRepository()


# ---------------------------------------------------------------------------
# Tenant DB repository — all tenant users
# ---------------------------------------------------------------------------

class TenantUserRepository:
    """Queries a tenant DB session (injected). All tenant users live here."""

    @staticmethod
    def _to_domain(row) -> User:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        return User(
            id=row.id,
            name=row.name,
            email=row.email,
            role=Role(row.role),
            avatar_color=row.avatar_color,
            password_hash=row.password_hash,
            is_active=row.is_active,
            project_ids=[],
        )

    def get_by_email(self, db: Session, email: str) -> User | None:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        row = db.execute(
            select(TenantUserTable).where(TenantUserTable.email == email)
        ).scalar_one_or_none()
        return self._to_domain(row) if row else None

    def get_by_id(self, db: Session, user_id: str) -> User | None:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        row = db.execute(
            select(TenantUserTable).where(TenantUserTable.id == user_id)
        ).scalar_one_or_none()
        return self._to_domain(row) if row else None

    def list_users(self, db: Session) -> list[User]:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        rows = list(
            db.execute(
                select(TenantUserTable).order_by(TenantUserTable.created_at.asc())
            ).scalars()
        )
        return [self._to_domain(r) for r in rows]

    def create_user(
        self,
        db: Session,
        *,
        name: str,
        email: str,
        role: Role,
        password: str,
        is_active: bool = True,
    ) -> User:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        existing = self.get_by_email(db, email)
        if existing is not None:
            raise ValueError("A user already exists with this email")

        now = datetime.now(UTC)
        user_id = f"usr_{uuid.uuid4().hex[:12]}"
        row = TenantUserTable(
            id=user_id,
            name=name,
            email=email,
            role=role.value,
            avatar_color=_avatar_color_for(email),
            password_hash=hash_password(password),
            is_active=is_active,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        created = self.get_by_id(db, user_id)
        if created is None:
            raise RuntimeError("User was not persisted correctly")
        return created

    def create_or_activate_invited_user(
        self,
        db: Session,
        *,
        email: str,
        name: str,
        role: Role,
        password: str,
    ) -> User:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        now = datetime.now(UTC)
        row = db.execute(
            select(TenantUserTable).where(TenantUserTable.email == email)
        ).scalar_one_or_none()
        if row is None:
            user_id = f"usr_{uuid.uuid4().hex[:12]}"
            row = TenantUserTable(
                id=user_id,
                name=name,
                email=email,
                role=role.value,
                avatar_color=_avatar_color_for(email),
                password_hash=hash_password(password),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            db.add(row)
        else:
            row.name = name
            row.role = role.value
            row.password_hash = hash_password(password)
            row.is_active = True
            row.updated_at = now
        db.flush()
        user_id = row.id
        result = self.get_by_id(db, user_id)
        if result is None:
            raise RuntimeError("User was not persisted correctly")
        return result

    def update_user(
        self,
        db: Session,
        *,
        user_id: str,
        name: str | None = None,
        email: str | None = None,
        role: Role | None = None,
        password: str | None = None,
        is_active: bool | None = None,
    ) -> User | None:
        from app.db.tenant_models import UserTable as TenantUserTable  # noqa: PLC0415
        now = datetime.now(UTC)
        row = db.execute(
            select(TenantUserTable).where(TenantUserTable.id == user_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        if name is not None:
            row.name = name
        if email is not None:
            row.email = email
        if role is not None:
            row.role = role.value
        if password is not None:
            row.password_hash = hash_password(password)
        if is_active is not None:
            row.is_active = is_active
        row.updated_at = now
        db.flush()
        return self.get_by_id(db, user_id)

    def delete_user(self, db: Session, *, user_id: str) -> bool:
        from app.db.tenant_models import UserTable as TenantUserTable, RefreshTokenTable as TenantRefreshTokenTable  # noqa: PLC0415
        row = db.execute(
            select(TenantUserTable).where(TenantUserTable.id == user_id)
        ).scalar_one_or_none()
        if row is None:
            return False
        db.execute(delete(TenantRefreshTokenTable).where(TenantRefreshTokenTable.user_id == user_id))
        db.delete(row)
        return True


tenant_user_repository = TenantUserRepository()
