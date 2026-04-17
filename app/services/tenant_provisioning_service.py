import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from sqlalchemy import create_engine, text

from app.core.settings import get_settings
from app.db.session import _normalize_sync_url
from app.db.tenant_base import TenantBase


class TenantProvisioningError(RuntimeError):
    pass


class TenantProvisioningService:
    def provision(self, tenant_db_name: str) -> None:
        """Create the PostgreSQL database for a tenant, then run tenant migrations."""
        try:
            self._create_database(tenant_db_name)
            self._run_migrations(tenant_db_name)
        except TenantProvisioningError:
            raise
        except Exception as exc:
            raise TenantProvisioningError(
                f"Failed to provision tenant DB '{tenant_db_name}': {exc}"
            ) from exc

    @staticmethod
    def _build_tenant_db_url(tenant_db_name: str) -> str:
        settings = get_settings()
        parsed = urlparse(_normalize_sync_url(settings.database_url))

        if parsed.scheme.startswith("sqlite"):
            current_path = Path(parsed.path)
            suffix = current_path.suffix or ".db"
            tenant_path = current_path.with_name(f"{tenant_db_name}{suffix}")
            return urlunparse(parsed._replace(path=str(tenant_path)))

        return urlunparse(parsed._replace(path=f"/{tenant_db_name}"))

    def _create_database(self, tenant_db_name: str) -> None:
        settings = get_settings()
        parsed = urlparse(_normalize_sync_url(settings.database_url))

        if parsed.scheme.startswith("sqlite"):
            tenant_db_url = self._build_tenant_db_url(tenant_db_name)
            tenant_db_path = Path(urlparse(tenant_db_url).path)
            tenant_db_path.parent.mkdir(parents=True, exist_ok=True)
            tenant_db_path.touch(exist_ok=True)
            return

        # Connect to the maintenance DB (postgres) to create the tenant DB
        maintenance_url = urlunparse(parsed._replace(path="/postgres"))
        try:
            engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT")
            with engine.connect() as conn:
                # Check if DB already exists
                result = conn.execute(
                    text("SELECT 1 FROM pg_database WHERE datname = :name"),
                    {"name": tenant_db_name},
                )
                if result.fetchone():
                    return  # Already exists — idempotent
                conn.execute(text(f'CREATE DATABASE "{tenant_db_name}"'))
        except Exception as exc:
            raise TenantProvisioningError(f"Failed to create tenant DB '{tenant_db_name}': {exc}") from exc
        finally:
            if "engine" in locals():
                engine.dispose()

    def _run_migrations(self, tenant_db_name: str) -> None:
        tenant_db_url = self._build_tenant_db_url(tenant_db_name)

        if tenant_db_url.startswith("sqlite"):
            import app.db.tenant_models  # noqa: F401, PLC0415

            engine = create_engine(
                tenant_db_url,
                future=True,
                connect_args={"check_same_thread": False},
            )
            try:
                TenantBase.metadata.create_all(bind=engine)
            except Exception as exc:
                raise TenantProvisioningError(
                    f"Migration failed for '{tenant_db_name}': {exc}"
                ) from exc
            finally:
                engine.dispose()
            return

        # alembic_tenant.ini lives at apps/api/alembic_tenant.ini
        api_dir = Path(__file__).resolve().parents[2]  # apps/api/
        alembic_ini = api_dir / "alembic_tenant.ini"

        env = os.environ.copy()
        env["TENANT_DATABASE_URL"] = tenant_db_url

        alembic_bin = Path(sys.executable).parent / "alembic"
        result = subprocess.run(
            [str(alembic_bin), "-c", str(alembic_ini), "upgrade", "head"],
            capture_output=True,
            text=True,
            env=env,
            cwd=str(api_dir),
        )

        if result.returncode != 0:
            raise TenantProvisioningError(
                f"Migration failed for '{tenant_db_name}':\n{result.stderr}\n{result.stdout}"
            )

    def migrate_tenant(self, tenant_db_name: str) -> None:
        """Run tenant migrations for an existing tenant database."""
        try:
            self._run_migrations(tenant_db_name)
        except TenantProvisioningError:
            raise
        except Exception as exc:
            raise TenantProvisioningError(
                f"Failed to migrate tenant DB '{tenant_db_name}': {exc}"
            ) from exc

    def migrate_all_tenants(self, tenant_db_names: list[str]) -> None:
        """Run tenant migrations for all known tenant databases."""
        for tenant_db_name in tenant_db_names:
            self.migrate_tenant(tenant_db_name)


tenant_provisioning_service = TenantProvisioningService()
