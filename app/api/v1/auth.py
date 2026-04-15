from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.api.v1.authz import CurrentUserClaims, require_roles
from app.api.v1.deps import get_bearer_token, get_tenant_db
from app.core.settings import get_settings
from app.models.auth import Role
from app.repositories.invitation_repository import invitation_repository
from app.repositories.user_repository import user_repository, tenant_user_repository
from app.repositories.user_tenant_mapping_repository import user_tenant_mapping_repository
from app.schemas.auth import (
    InvitationAcceptRequest,
    InvitationAcceptResponse,
    InvitationCreateRequest,
    InvitationCreateResponse,
    InvitationListResponse,
    InvitationStatusResponse,
    InvitationSummary,
    LoginRequest,
    LoginResponse,
    RefreshRequest,
    RefreshResponse,
    TenantLookupRequest,
    TenantLookupResponse,
    UserCreateRequest,
    UserListResponse,
    UserProfile,
    UserUpdateRequest,
)
from app.services.auth_service import auth_service

router = APIRouter(prefix="/auth", tags=["auth"])


def to_profile(user, tenant_id: str | None = None) -> UserProfile:
    return UserProfile(
        id=user.id,
        name=user.name,
        email=user.email,
        role=user.role,
        avatar_color=user.avatar_color,
        is_active=user.is_active,
        projects=user.project_ids,
        tenant_id=tenant_id,
    )


def to_invitation_summary(invitation) -> InvitationSummary:
    inv_status = "pending"
    if invitation.is_accepted:
        inv_status = "accepted"
    elif invitation.is_expired:
        inv_status = "expired"

    return InvitationSummary(
        id=invitation.id,
        email=invitation.email,
        role=invitation.role,
        project_ids=invitation.project_ids,
        invited_by=invitation.invited_by,
        created_at=invitation.created_at,
        expires_at=invitation.expires_at,
        accepted_at=invitation.accepted_at,
        accepted_by=invitation.accepted_by,
        status=inv_status,
    )


@router.post("/lookup", response_model=TenantLookupResponse)
def tenant_lookup(payload: TenantLookupRequest) -> TenantLookupResponse:
    """Given an email, return whether it belongs to a superadmin (no tenant needed)
    or a regular user, along with the tenant_id to use for login."""
    # Check central DB first — only superadmin lives there
    central_user = user_repository.get_by_email(payload.email)
    if central_user is not None and central_user.is_active and central_user.role == Role.SUPERADMIN:
        return TenantLookupResponse(is_superadmin=True, tenant_id=None)

    # O(1) lookup via central user_tenant_mappings.email index
    tenant_id = user_tenant_mapping_repository.get_tenant_id_by_email(email=payload.email)
    return TenantLookupResponse(is_superadmin=False, tenant_id=tenant_id)


@router.post("/login", response_model=LoginResponse)
def login(
    payload: LoginRequest,
    response: Response,
    x_tenant_id: str | None = Header(default=None, alias="X-Tenant-ID"),
) -> LoginResponse:
    settings = get_settings()

    tenant_db_name: str | None = None
    if x_tenant_id:
        from app.repositories.tenant_repository import tenant_repository  # noqa: PLC0415
        tenant = tenant_repository.get_by_id(x_tenant_id)
        if tenant is None or tenant.status != "active":
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or inactive tenant")
        tenant_db_name = tenant.db_name

    access_token, refresh_token, user = auth_service.authenticate(
        email=payload.email,
        password=payload.password,
        tenant_id=x_tenant_id,
        tenant_db_name=tenant_db_name,
    )
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=refresh_token,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
        path="/",
    )
    return LoginResponse(
        access_token=access_token,
        expires_in=settings.access_token_expire_minutes * 60,
        user=to_profile(user, tenant_id=x_tenant_id),
    )


@router.post("/refresh", response_model=RefreshResponse)
def refresh(request: Request, response: Response, payload: RefreshRequest | None = None) -> RefreshResponse:
    settings = get_settings()
    refresh_token = (payload.refresh_token if payload else None) or request.cookies.get(
        settings.refresh_cookie_name
    )
    if not refresh_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token missing")

    access_token, new_refresh_token, _user = auth_service.refresh(refresh_token=refresh_token)
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=new_refresh_token,
        httponly=True,
        secure=settings.refresh_cookie_secure,
        samesite=settings.refresh_cookie_samesite,
        max_age=settings.refresh_token_expire_days * 24 * 60 * 60,
        path="/",
    )
    return RefreshResponse(
        access_token=access_token,
        expires_in=settings.access_token_expire_minutes * 60,
    )


@router.post("/logout")
def logout(request: Request, response: Response, payload: RefreshRequest | None = None) -> dict[str, str]:
    settings = get_settings()
    refresh_token = (payload.refresh_token if payload else None) or request.cookies.get(
        settings.refresh_cookie_name
    )
    if refresh_token:
        auth_service.logout(refresh_token=refresh_token)
    response.delete_cookie(settings.refresh_cookie_name, path="/")
    return {"status": "success"}


@router.get("/me", response_model=UserProfile)
def me(access_token: str = Depends(get_bearer_token)) -> UserProfile:
    from app.core.security import decode_token  # noqa: PLC0415
    user = auth_service.me(access_token=access_token)
    try:
        payload = decode_token(access_token, expected_type="access")
        tenant_id = payload.get("tenant_id")
    except Exception:
        tenant_id = None
    return to_profile(user, tenant_id=tenant_id)


# ---------------------------------------------------------------------------
# User management — tenant-scoped (requires X-Tenant-ID middleware)
# ---------------------------------------------------------------------------

@router.get("/users", response_model=UserListResponse)
def list_users(
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> UserListResponse:
    users = tenant_user_repository.list_users(db)
    return UserListResponse(users=[to_profile(u, tenant_id=claims.tenant_id) for u in users])


@router.get("/users/{user_id}", response_model=UserProfile)
def get_user(
    user_id: str,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> UserProfile:
    user = tenant_user_repository.get_by_id(db, user_id)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return to_profile(user, tenant_id=claims.tenant_id)


@router.post("/users", response_model=UserProfile, status_code=status.HTTP_201_CREATED)
def create_user(
    payload: UserCreateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> UserProfile:
    try:
        user = tenant_user_repository.create_user(
            db,
            name=payload.name,
            email=payload.email,
            role=payload.role,
            password=payload.password,
            is_active=payload.is_active,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    # Register user→tenant mapping for login resolution
    if claims.tenant_id and not user_tenant_mapping_repository.exists(user_id=user.id, tenant_id=claims.tenant_id):
        user_tenant_mapping_repository.create(user_id=user.id, email=user.email, tenant_id=claims.tenant_id)
    return to_profile(user, tenant_id=claims.tenant_id)


@router.patch("/users/{user_id}", response_model=UserProfile)
def update_user(
    user_id: str,
    payload: UserUpdateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> UserProfile:
    if user_id == claims.user_id and payload.is_active is False:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot deactivate your own account",
        )

    user = tenant_user_repository.update_user(
        db,
        user_id=user_id,
        role=payload.role,
        is_active=payload.is_active,
    )
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return to_profile(user, tenant_id=claims.tenant_id)


@router.delete("/users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: str,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> Response:
    if user_id == claims.user_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot delete your own account",
        )

    deleted = tenant_user_repository.delete_user(db, user_id=user_id)
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Invitations — tenant-scoped
# ---------------------------------------------------------------------------

@router.post("/invitations", response_model=InvitationCreateResponse)
def create_invitation(
    payload: InvitationCreateRequest,
    claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> InvitationCreateResponse:
    settings = get_settings()
    result = auth_service.create_invitation(
        db=db,
        email=payload.email,
        role=payload.role,
        project_ids=payload.project_ids,
        invited_by=claims.user_id,
        expires_in_hours=payload.expires_in_hours,
    )
    tenant_param = f"?tenant_id={claims.tenant_id}" if claims.tenant_id else ""
    return InvitationCreateResponse(
        invitation_id=result.invitation.id,
        invitation_url=f"{settings.web_app_base_url.rstrip('/')}/auth/invite/{result.raw_token}{tenant_param}",
        email=result.invitation.email,
        role=result.invitation.role,
        project_ids=result.invitation.project_ids,
        expires_at=result.invitation.expires_at,
    )


@router.get("/invitations", response_model=InvitationListResponse)
def list_invitations(
    _claims: CurrentUserClaims = Depends(require_roles(Role.ADMIN)),
    db: Session = Depends(get_tenant_db),
) -> InvitationListResponse:
    invitations = invitation_repository.list_invitations(db)
    return InvitationListResponse(invitations=[to_invitation_summary(inv) for inv in invitations])


@router.get("/invitations/{token}", response_model=InvitationStatusResponse)
def get_invitation(
    token: str,
    db: Session = Depends(get_tenant_db),
) -> InvitationStatusResponse:
    invitation = auth_service.get_invitation_for_acceptance(db=db, token=token)
    return InvitationStatusResponse(
        email=invitation.email,
        role=invitation.role,
        project_ids=invitation.project_ids,
        expires_at=invitation.expires_at,
        status="pending",
    )


@router.post("/invitations/{token}/accept", response_model=InvitationAcceptResponse)
def accept_invitation(
    token: str,
    payload: InvitationAcceptRequest,
    db: Session = Depends(get_tenant_db),
) -> InvitationAcceptResponse:
    user = auth_service.accept_invitation(
        db=db,
        token=token,
        name=payload.name,
        password=payload.password,
    )
    return InvitationAcceptResponse(
        message="Invitation accepted",
        email=user.email,
    )
