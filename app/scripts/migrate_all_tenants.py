from app.repositories.tenant_repository import tenant_repository
from app.services.tenant_provisioning_service import (
    TenantProvisioningError,
    tenant_provisioning_service,
)


def main() -> int:
    tenants = tenant_repository.list_all()
    tenant_db_names = [tenant.db_name for tenant in tenants]

    if not tenant_db_names:
        print("No tenants found. Nothing to migrate.")
        return 0

    print(f"Applying tenant migrations to {len(tenant_db_names)} tenant database(s)...")

    try:
        tenant_provisioning_service.migrate_all_tenants(tenant_db_names)
    except TenantProvisioningError as exc:
        print(str(exc))
        return 1

    for tenant in tenants:
        print(f"- migrated {tenant.id} ({tenant.db_name})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
