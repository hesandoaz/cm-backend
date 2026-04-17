from contextlib import asynccontextmanager
import logging

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import api_router
from app.core.settings import get_settings
from app.db.bootstrap import bootstrap_seed_data
from app.middleware.tenancy import TenancyMiddleware

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s:     %(name)s - %(message)s",
)

# Silence noisy third-party HTTP / AI library loggers
for _noisy in (
    "httpx",
    "httpcore",
    "openai",
    "openai._base_client",
    "langchain",
    "langchain_core",
    "langchain_community",
    "langchain_openai",
    "langchain_postgres",
    "langchain_cohere",
    "langsmith",
    "langgraph",
    "psycopg",
    "psycopg_pool",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
    "urllib3",
    "anthropic",
):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

settings = get_settings()


def _run_tenant_migrations() -> None:
    """Ensure every known tenant has its database created and migrated to head."""
    from app.repositories.tenant_repository import tenant_repository
    from app.services.tenant_provisioning_service import (
        TenantProvisioningError,
        tenant_provisioning_service,
    )

    tenants = tenant_repository.list_all()
    if not tenants:
        return
    for tenant in tenants:
        try:
            tenant_provisioning_service.provision(tenant.db_name)
        except TenantProvisioningError as exc:
            print(f"Warning: tenant provisioning failed for '{tenant.db_name}': {exc}")
    print(f"Tenant provisioning checked for {len(tenants)} database(s).")


def _seed_default_apps() -> None:
    """Ensure the 'qa' app is enabled for all existing projects."""
    import uuid
    from datetime import UTC, datetime
    from app.repositories.tenant_repository import tenant_repository
    from app.db.tenant_session import tenant_session_scope
    from app.db.tenant_models import ProjectTable, ProjectAppTable
    from sqlalchemy import select, and_
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    tenants = tenant_repository.list_all()
    for tenant in tenants:
        try:
            with tenant_session_scope(tenant.db_name) as db:
                projects = db.execute(select(ProjectTable.id)).scalars().all()
                for project_id in projects:
                    now = datetime.now(UTC)
                    stmt = (
                        pg_insert(ProjectAppTable)
                        .values(
                            id=str(uuid.uuid4()),
                            project_id=project_id,
                            app_id="qa",
                            enabled=True,
                            enabled_by="system",
                            created_at=now,
                            updated_at=now,
                        )
                        .on_conflict_do_nothing(constraint="uq_project_app")
                    )
                    db.execute(stmt)
        except Exception as exc:
            print(f"Warning: seeding apps for tenant '{tenant.db_name}' failed: {exc}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    bootstrap_seed_data()
    _run_tenant_migrations()
    _seed_default_apps()
    yield


app = FastAPI(title=settings.app_name, lifespan=lifespan, root_path=settings.root_path)

allowed_origins = [origin.strip() for origin in settings.cors_allowed_origins.split(",") if origin.strip()]
allowed_methods = [method.strip() for method in settings.cors_allow_methods.split(",") if method.strip()]
allowed_headers = [header.strip() for header in settings.cors_allow_headers.split(",") if header.strip()]

app.add_middleware(TenancyMiddleware)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=allowed_methods,
    allow_headers=allowed_headers,
)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(api_router, prefix=settings.api_v1_prefix)


def custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
    )
    schema.setdefault("components", {}).setdefault("securitySchemes", {})["TenantID"] = {
        "type": "apiKey",
        "in": "header",
        "name": "X-Tenant-ID",
        "description": "Tenant identifier header",
    }
    # Apply TenantID scheme globally to every operation
    for path in schema.get("paths", {}).values():
        for operation in path.values():
            operation.setdefault("security", []).append({"TenantID": []})
    app.openapi_schema = schema
    return schema


app.openapi = custom_openapi
