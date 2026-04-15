import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import UserTenantMappingTable
from app.db.session import session_scope


class UserTenantMappingRepository:
    def list_by_tenant(self, *, tenant_id: str) -> list[str]:
        """Returns list of user_ids mapped to the given tenant."""
        with session_scope() as session:
            return list(
                session.execute(
                    select(UserTenantMappingTable.user_id)
                    .where(UserTenantMappingTable.tenant_id == tenant_id)
                    .order_by(UserTenantMappingTable.created_at.asc())
                ).scalars()
            )

    def list_by_user(self, *, user_id: str) -> list[str]:
        """Returns list of tenant_ids mapped to the given user."""
        with session_scope() as session:
            return list(
                session.execute(
                    select(UserTenantMappingTable.tenant_id)
                    .where(UserTenantMappingTable.user_id == user_id)
                    .order_by(UserTenantMappingTable.created_at.asc())
                ).scalars()
            )

    def get_tenant_id_by_email(self, *, email: str) -> str | None:
        """Return the first tenant_id for a given email (O(1) central DB lookup)."""
        with session_scope() as session:
            row = session.execute(
                select(UserTenantMappingTable.tenant_id)
                .where(UserTenantMappingTable.email == email)
                .limit(1)
            ).first()
            return row[0] if row else None

    def create(self, *, user_id: str, email: str, tenant_id: str) -> None:
        now = datetime.now(UTC)
        mapping = UserTenantMappingTable(
            id=f"utm_{uuid.uuid4().hex[:12]}",
            user_id=user_id,
            email=email,
            tenant_id=tenant_id,
            created_at=now,
        )
        with session_scope() as session:
            session.add(mapping)

    def update_email(self, *, user_id: str, tenant_id: str, email: str) -> bool:
        with session_scope() as session:
            row = session.execute(
                select(UserTenantMappingTable)
                .where(UserTenantMappingTable.user_id == user_id)
                .where(UserTenantMappingTable.tenant_id == tenant_id)
            ).scalar_one_or_none()
            if row is None:
                return False
            row.email = email
            return True

    def exists(self, *, user_id: str, tenant_id: str) -> bool:
        with session_scope() as session:
            row = session.execute(
                select(UserTenantMappingTable.id)
                .where(UserTenantMappingTable.user_id == user_id)
                .where(UserTenantMappingTable.tenant_id == tenant_id)
            ).first()
            return row is not None


user_tenant_mapping_repository = UserTenantMappingRepository()
