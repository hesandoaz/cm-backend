from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from app.core.security import hash_password
from app.db.models import TenantTable, UserTable, UserTenantMappingTable
from app.db.session import session_scope


def bootstrap_seed_data() -> None:
    try:
        with session_scope() as session:
            existing_superadmin = session.execute(
                select(UserTable.id).where(UserTable.role == "superadmin")
            ).first()
            if existing_superadmin:
                return

            now = datetime.now(UTC)

            # --- Superadmin user (central DB only) ---
            superadmin = UserTable(
                id="usr_superadmin_001",
                name="Super Admin",
                email="superadmin@cm-ai.local",
                role="superadmin",
                avatar_color="#7C3AED",
                password_hash=hash_password("SuperAdmin123!"),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            session.add(superadmin)

            # --- Demo tenant record ---
            demo_tenant = TenantTable(
                id="tnt_demo_001",
                name="Demo Tenant",
                domain="demo.cm-ai.local",
                status="active",
                db_name="tenant_tnt_demo_001",
                created_at=now,
            )
            session.add(demo_tenant)

            # UserTenantMappings will be added after we create users in the tenant DB.
            # We pre-register them here so the mapping IDs are stable.
            session.add(UserTenantMappingTable(
                id="utm_admin_001",
                user_id="usr_admin_001",
                email="admin@cm-ai.local",
                tenant_id="tnt_demo_001",
                created_at=now,
            ))
            session.add(UserTenantMappingTable(
                id="utm_eng_001",
                user_id="usr_eng_001",
                email="engineer@cm-ai.local",
                tenant_id="tnt_demo_001",
                created_at=now,
            ))

        # --- Provision the demo tenant DB and seed all tenant data ---
        _provision_demo_tenant()

    except (ProgrammingError, SQLAlchemyError) as exc:
        import logging
        logger = logging.getLogger(__name__)
        logger.error(
            "Database schema is not initialized. Run 'alembic upgrade head' first. "
            "Skipping bootstrap_seed_data(). Error: %s", exc
        )
        return


def _provision_demo_tenant() -> None:
    """Provision the demo tenant PostgreSQL DB and seed demo users, projects, and folders."""
    from app.services.tenant_provisioning_service import TenantProvisioningError, tenant_provisioning_service  # noqa: PLC0415
    from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415
    from app.db.tenant_models import UserTable as TenantUserTable, ProjectTable, ProjectMemberTable, FolderTable  # noqa: PLC0415
    import uuid  # noqa: PLC0415

    tenant_db_name = "tenant_tnt_demo_001"

    try:
        tenant_provisioning_service.provision(tenant_db_name)
    except TenantProvisioningError:
        # If provisioning fails (e.g. not PostgreSQL), skip tenant seeding
        return

    now = datetime.now(UTC)

    try:
        with tenant_session_scope(tenant_db_name) as db:
            # Check if already seeded
            existing = db.execute(select(TenantUserTable.id)).first()
            if existing:
                return

            # --- Tenant users (live in tenant DB, NOT central DB) ---
            admin = TenantUserTable(
                id="usr_admin_001",
                name="CM Admin",
                email="admin@cm-ai.local",
                role="admin",
                avatar_color="#2563EB",
                password_hash=hash_password("Admin123!"),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            engineer = TenantUserTable(
                id="usr_eng_001",
                name="CM Engineer",
                email="engineer@cm-ai.local",
                role="cm_engineer",
                avatar_color="#16A34A",
                password_hash=hash_password("Engineer123!"),
                is_active=True,
                created_at=now,
                updated_at=now,
            )
            db.add(admin)
            db.add(engineer)
            db.flush()

            # --- Projects ---
            projects = [
                ProjectTable(id="prj_001", name="CM-AI Demo Project A", created_at=now),
                ProjectTable(id="prj_002", name="CM-AI Demo Project B", created_at=now),
            ]
            for project in projects:
                db.add(project)
            db.flush()

            # --- Project memberships ---
            memberships = [
                ProjectMemberTable(id="pm_admin_001", user_id="usr_admin_001", project_id="prj_001", created_at=now),
                ProjectMemberTable(id="pm_admin_002", user_id="usr_admin_001", project_id="prj_002", created_at=now),
                ProjectMemberTable(id="pm_eng_001", user_id="usr_eng_001", project_id="prj_001", created_at=now),
            ]
            for membership in memberships:
                db.add(membership)
            db.flush()

            # --- Folders ---
            folders = [
                FolderTable(id=f"fld_{uuid.uuid4().hex[:12]}", project_id="prj_001", name="Admin", path="admin", parent_id=None, sort_order=10, created_at=now),
                FolderTable(id=f"fld_{uuid.uuid4().hex[:12]}", project_id="prj_001", name="Contracts", path="contracts", parent_id=None, sort_order=20, created_at=now),
                FolderTable(id=f"fld_{uuid.uuid4().hex[:12]}", project_id="prj_001", name="Design", path="design", parent_id=None, sort_order=30, created_at=now),
                FolderTable(id=f"fld_{uuid.uuid4().hex[:12]}", project_id="prj_002", name="Admin", path="admin", parent_id=None, sort_order=10, created_at=now),
                FolderTable(id=f"fld_{uuid.uuid4().hex[:12]}", project_id="prj_002", name="Reports", path="reports", parent_id=None, sort_order=20, created_at=now),
            ]
            for folder in folders:
                db.add(folder)

    except Exception:
        # Tenant DB seeding is best-effort on bootstrap
        pass
