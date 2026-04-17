import uuid
from dataclasses import dataclass

from fastapi import HTTPException, status

from app.core.security import (
    TokenError,
    create_access_token,
    create_refresh_token,
    decode_token,
    verify_password,
)
from app.models.auth import Invitation, Role, User
from app.repositories.invitation_repository import invitation_repository
from app.repositories.refresh_session_repository import (
    refresh_session_repository,
    tenant_refresh_session_repository,
)
from app.repositories.user_repository import tenant_user_repository, user_repository


@dataclass
class InvitationCreationResult:
    raw_token: str
    invitation: Invitation


class AuthService:
    # ------------------------------------------------------------------
    # Login — two paths
    # ------------------------------------------------------------------

    def authenticate(
        self,
        *,
        email: str,
        password: str,
        tenant_id: str | None = None,
        tenant_db_name: str | None = None,
    ) -> tuple[str, str, User]:
        """Authenticate a user.

        If tenant_id + tenant_db_name are provided, look up the user in the
        tenant DB. Otherwise fall back to the central DB (superadmin only).
        """
        if tenant_db_name:
            return self._authenticate_tenant_user(
                email=email,
                password=password,
                tenant_id=tenant_id,
                tenant_db_name=tenant_db_name,
            )
        return self._authenticate_central_user(email=email, password=password)

    def _authenticate_central_user(self, *, email: str, password: str) -> tuple[str, str, User]:
        """Central DB path — superadmin only."""
        user = user_repository.get_by_email(email)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
        if user.role != Role.SUPERADMIN:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Tenant ID is required for non-superadmin users",
            )
        if not verify_password(password, user.password_hash):
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

        token_id = str(uuid.uuid4())
        access_token = create_access_token(
            subject=user.id,
            role=user.role.value,
            project_ids=[],
            tenant_id=None,
        )
        refresh_token = create_refresh_token(subject=user.id, token_id=token_id)
        refresh_session_repository.create(token_id=token_id, user_id=user.id)
        return access_token, refresh_token, user

    def _authenticate_tenant_user(
        self,
        *,
        email: str,
        password: str,
        tenant_id: str,
        tenant_db_name: str,
    ) -> tuple[str, str, User]:
        """Tenant DB path — all non-superadmin users."""
        from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

        with tenant_session_scope(tenant_db_name) as db:
            user = tenant_user_repository.get_by_email(db, email)
            if user is None or not user.is_active:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")
            if not verify_password(password, user.password_hash):
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid credentials")

            token_id = str(uuid.uuid4())
            access_token = create_access_token(
                subject=user.id,
                role=user.role.value,
                project_ids=[],
                tenant_id=tenant_id,
            )
            refresh_token = create_refresh_token(subject=user.id, token_id=token_id, tenant_id=tenant_id)
            tenant_refresh_session_repository.create(db, token_id=token_id, user_id=user.id)
            return access_token, refresh_token, user

    # ------------------------------------------------------------------
    # Token refresh — routes by tenant_id in existing token
    # ------------------------------------------------------------------

    def refresh(self, *, refresh_token: str) -> tuple[str, str, User]:
        try:
            refresh_payload = decode_token(refresh_token, expected_type="refresh")
        except TokenError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        token_id = refresh_payload.get("jti")
        if token_id is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token ID missing")

        user_id = refresh_payload.get("sub")
        tenant_id_claim = refresh_payload.get("tenant_id")

        from app.repositories.tenant_repository import tenant_repository  # noqa: PLC0415
        from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

        # Fast path: newer tokens carry tenant_id directly — one DB hop.
        if tenant_id_claim:
            tenant = tenant_repository.get_by_id(tenant_id_claim)
            if tenant is None or tenant.status != "active":
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is invalid")
            with tenant_session_scope(tenant.db_name) as db:
                return self._rotate_tenant_refresh(
                    db=db, tenant_id=tenant_id_claim, token_id=token_id, user_id=user_id
                )

        # Legacy path: token has no tenant_id claim. Probe central first
        # (superadmin), then fall back to the user→tenant mapping.
        central_session = refresh_session_repository.get(token_id)
        if central_session is not None:
            return self._refresh_central(token_id=token_id, user_id=user_id, session=central_session)

        from app.repositories.user_tenant_mapping_repository import user_tenant_mapping_repository  # noqa: PLC0415

        tenant_ids = user_tenant_mapping_repository.list_by_user(user_id=user_id)
        if not tenant_ids:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is invalid")

        for tenant_id in tenant_ids:
            tenant = tenant_repository.get_by_id(tenant_id)
            if tenant is None or tenant.status != "active":
                continue
            with tenant_session_scope(tenant.db_name) as db:
                session = tenant_refresh_session_repository.get(db, token_id)
                if session is not None and session.is_active:
                    return self._rotate_tenant_refresh(
                        db=db, tenant_id=tenant_id, token_id=token_id, user_id=user_id
                    )

        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is invalid")

    def _rotate_tenant_refresh(
        self, *, db, tenant_id: str, token_id: str, user_id: str
    ) -> tuple[str, str, User]:
        session = tenant_refresh_session_repository.get(db, token_id)
        if session is None or not session.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is invalid")
        tenant_refresh_session_repository.revoke(db, token_id)
        user = tenant_user_repository.get_by_id(db, user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User is inactive")
        new_token_id = str(uuid.uuid4())
        new_access_token = create_access_token(
            subject=user.id,
            role=user.role.value,
            project_ids=[],
            tenant_id=tenant_id,
        )
        new_refresh_token = create_refresh_token(
            subject=user.id, token_id=new_token_id, tenant_id=tenant_id
        )
        tenant_refresh_session_repository.create(db, token_id=new_token_id, user_id=user.id)
        return new_access_token, new_refresh_token, user

    def _refresh_central(self, *, token_id: str, user_id: str, session) -> tuple[str, str, User]:
        if not session.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Refresh token is invalid")
        user = user_repository.get_by_id(user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User is inactive")
        refresh_session_repository.revoke(token_id)
        new_token_id = str(uuid.uuid4())
        new_access_token = create_access_token(
            subject=user.id,
            role=user.role.value,
            project_ids=[],
            tenant_id=None,
        )
        new_refresh_token = create_refresh_token(subject=user.id, token_id=new_token_id)
        refresh_session_repository.create(token_id=new_token_id, user_id=user.id)
        return new_access_token, new_refresh_token, user

    # ------------------------------------------------------------------
    # Logout — revoke refresh token in correct DB
    # ------------------------------------------------------------------

    def logout(self, *, refresh_token: str) -> None:
        try:
            payload = decode_token(refresh_token, expected_type="refresh")
        except TokenError:
            return
        token_id = payload.get("jti")
        if not token_id:
            return

        user_id = payload.get("sub", "")

        # Try central first
        central_session = refresh_session_repository.get(token_id)
        if central_session is not None:
            refresh_session_repository.revoke(token_id)
            return

        # Tenant path
        from app.repositories.user_tenant_mapping_repository import user_tenant_mapping_repository  # noqa: PLC0415
        from app.repositories.tenant_repository import tenant_repository  # noqa: PLC0415
        from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

        for tenant_id in user_tenant_mapping_repository.list_by_user(user_id=user_id):
            tenant = tenant_repository.get_by_id(tenant_id)
            if tenant is None:
                continue
            with tenant_session_scope(tenant.db_name) as db:
                session = tenant_refresh_session_repository.get(db, token_id)
                if session is not None:
                    tenant_refresh_session_repository.revoke(db, token_id)
                    return

    # ------------------------------------------------------------------
    # Me — resolve user from access token
    # ------------------------------------------------------------------

    def me(self, *, access_token: str) -> User:
        try:
            payload = decode_token(access_token, expected_type="access")
        except TokenError as exc:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

        user_id = payload["sub"]
        tenant_id = payload.get("tenant_id")

        if tenant_id is None:
            # Superadmin
            user = user_repository.get_by_id(user_id)
            if user is None or not user.is_active:
                raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
            return user

        # Tenant user — resolve DB from tenant
        from app.repositories.tenant_repository import tenant_repository  # noqa: PLC0415
        from app.db.tenant_session import tenant_session_scope  # noqa: PLC0415

        tenant = tenant_repository.get_by_id(tenant_id)
        if tenant is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Tenant not found")
        with tenant_session_scope(tenant.db_name) as db:
            user = tenant_user_repository.get_by_id(db, user_id)
        if user is None or not user.is_active:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User not found")
        return user

    # ------------------------------------------------------------------
    # Invitations — tenant DB scoped
    # ------------------------------------------------------------------

    def create_invitation(
        self,
        *,
        db,
        email: str,
        role: Role,
        project_ids: list[str],
        invited_by: str,
        expires_in_hours: int,
    ) -> InvitationCreationResult:
        existing_user = tenant_user_repository.get_by_email(db, email)
        if existing_user and existing_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An active user already exists with this email",
            )
        raw_token, invitation = invitation_repository.create(
            db,
            email=email,
            role=role,
            project_ids=project_ids,
            invited_by=invited_by,
            expires_in_hours=expires_in_hours,
        )
        return InvitationCreationResult(raw_token=raw_token, invitation=invitation)

    def get_invitation_for_acceptance(self, *, db, token: str) -> Invitation:
        invitation = invitation_repository.get_by_token(db, token)
        if invitation is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Invitation not found")
        if invitation.is_accepted:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Invitation already accepted")
        if invitation.is_expired:
            raise HTTPException(status_code=status.HTTP_410_GONE, detail="Invitation has expired")
        return invitation

    def accept_invitation(self, *, db, token: str, name: str, password: str) -> User:
        invitation = self.get_invitation_for_acceptance(db=db, token=token)
        existing_user = tenant_user_repository.get_by_email(db, invitation.email)
        if existing_user and existing_user.is_active:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="User has already been activated",
            )
        user = tenant_user_repository.create_or_activate_invited_user(
            db,
            email=invitation.email,
            name=name,
            role=invitation.role,
            password=password,
        )
        invitation_repository.mark_accepted(db, token, accepted_by=user.id)
        return user


auth_service = AuthService()
