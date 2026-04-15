from fastapi import APIRouter, Depends, HTTPException, status

from app.api.v1.authz import CurrentUserClaims, require_superadmin
from app.repositories.tenant_repository import tenant_repository
from app.repositories.user_repository import tenant_user_repository
from app.repositories.user_tenant_mapping_repository import user_tenant_mapping_repository
from app.schemas.superadmin import (
    TenantCreateRequest,
    TenantListResponse,
    TenantSummary,
    TenantUpdateRequest,
    TenantUserCreateRequest,
    TenantUserListResponse,
    TenantUserResponse,
    TenantUserUpdateRequest,
)
from app.services.tenant_provisioning_service import TenantProvisioningError, tenant_provisioning_service

router = APIRouter(prefix="/superadmin", tags=["superadmin"])


def _to_tenant_summary(tenant) -> TenantSummary:
    return TenantSummary(
        id=tenant.id,
        name=tenant.name,
        domain=tenant.domain,
        status=tenant.status,
        db_name=tenant.db_name,
        created_at=tenant.created_at,
    )


def _to_user_response(user) -> TenantUserResponse:
    return TenantUserResponse(
        id=user.id,
        name=user.name,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
    )


@router.post("/tenants", response_model=TenantSummary, status_code=status.HTTP_201_CREATED)
def create_tenant(
    payload: TenantCreateRequest,
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantSummary:
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Tenant name is required")

    tenant = tenant_repository.create(name=name, domain=payload.domain)

    try:
        tenant_provisioning_service.provision(tenant.db_name)
    except TenantProvisioningError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=str(exc)) from exc

    return _to_tenant_summary(tenant)


@router.get("/tenants", response_model=TenantListResponse)
def list_tenants(
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantListResponse:
    tenants = tenant_repository.list_all()
    return TenantListResponse(tenants=[_to_tenant_summary(t) for t in tenants])


@router.patch("/tenants/{tenant_id}", response_model=TenantSummary)
def update_tenant(
    tenant_id: str,
    payload: TenantUpdateRequest,
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantSummary:
    tenant = tenant_repository.update(
        tenant_id=tenant_id,
        name=payload.name,
        domain=payload.domain,
        status=payload.status,
    )
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")
    return _to_tenant_summary(tenant)


@router.post("/tenants/{tenant_id}/users", response_model=TenantUserResponse, status_code=status.HTTP_201_CREATED)
def create_tenant_user(
    tenant_id: str,
    payload: TenantUserCreateRequest,
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantUserResponse:
    from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

    tenant = tenant_repository.get_by_id(tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")

    with tenant_session_scope(tenant.db_name) as db:
        try:
            user = tenant_user_repository.create_user(
                db,
                name=payload.name,
                email=payload.email,
                role=payload.role,
                password=payload.password,
                is_active=True,
            )
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    if not user_tenant_mapping_repository.exists(user_id=user.id, tenant_id=tenant_id):
        user_tenant_mapping_repository.create(user_id=user.id, email=user.email, tenant_id=tenant_id)

    return _to_user_response(user)


@router.get("/tenants/{tenant_id}/users", response_model=TenantUserListResponse)
def list_tenant_users(
    tenant_id: str,
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantUserListResponse:
    from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

    tenant = tenant_repository.get_by_id(tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")

    with tenant_session_scope(tenant.db_name) as db:
        users = tenant_user_repository.list_users(db)

    return TenantUserListResponse(users=[_to_user_response(u) for u in users])


@router.patch("/tenants/{tenant_id}/users/{user_id}", response_model=TenantUserResponse)
def update_tenant_user(
    tenant_id: str,
    user_id: str,
    payload: TenantUserUpdateRequest,
    _claims: CurrentUserClaims = Depends(require_superadmin),
) -> TenantUserResponse:
    from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

    tenant = tenant_repository.get_by_id(tenant_id)
    if tenant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tenant not found")

    with tenant_session_scope(tenant.db_name) as db:
        existing_user = tenant_user_repository.get_by_id(db, user_id)
        if existing_user is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

        user = tenant_user_repository.update_user(
            db,
            user_id=user_id,
            name=payload.name,
            email=payload.email,
            password=payload.password,
            is_active=payload.is_active,
        )

    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    if payload.email is not None and payload.email != existing_user.email:
        updated_mapping = user_tenant_mapping_repository.update_email(
            user_id=user.id,
            tenant_id=tenant_id,
            email=user.email,
        )
        if not updated_mapping:
            user_tenant_mapping_repository.create(user_id=user.id, email=user.email, tenant_id=tenant_id)

    return _to_user_response(user)
