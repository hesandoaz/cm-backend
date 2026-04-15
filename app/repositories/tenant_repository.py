import uuid
from datetime import UTC, datetime

from sqlalchemy import select

from app.db.models import TenantTable
from app.db.session import session_scope
from app.models.auth import Tenant


class TenantRepository:
    @staticmethod
    def _to_domain(row: TenantTable) -> Tenant:
        return Tenant(
            id=row.id,
            name=row.name,
            domain=row.domain,
            status=row.status,
            db_name=row.db_name,
            created_at=row.created_at,
        )

    def get_by_id(self, tenant_id: str) -> Tenant | None:
        with session_scope() as session:
            row = session.execute(
                select(TenantTable).where(TenantTable.id == tenant_id)
            ).scalar_one_or_none()
            return self._to_domain(row) if row else None

    def list_all(self) -> list[Tenant]:
        with session_scope() as session:
            rows = list(
                session.execute(
                    select(TenantTable).order_by(TenantTable.created_at.asc())
                ).scalars()
            )
            return [self._to_domain(row) for row in rows]

    def create(self, *, name: str, domain: str | None) -> Tenant:
        now = datetime.now(UTC)
        tenant_id = f"tnt_{uuid.uuid4().hex[:12]}"
        db_name = f"tenant_{tenant_id.replace('-', '_')}"
        row = TenantTable(
            id=tenant_id,
            name=name,
            domain=domain,
            status="active",
            db_name=db_name,
            created_at=now,
        )
        with session_scope() as session:
            session.add(row)
        return self.get_by_id(tenant_id)  # type: ignore[return-value]

    def update(self, *, tenant_id: str, name: str | None, domain: str | None, status: str | None) -> Tenant | None:
        with session_scope() as session:
            row = session.execute(
                select(TenantTable).where(TenantTable.id == tenant_id)
            ).scalar_one_or_none()
            if row is None:
                return None
            if name is not None:
                row.name = name
            if domain is not None:
                row.domain = domain
            if status is not None:
                row.status = status
        return self.get_by_id(tenant_id)


tenant_repository = TenantRepository()
