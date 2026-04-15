import json
import re

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response

from app.repositories.tenant_repository import tenant_repository

# Exact paths and regex patterns that are exempt from tenant resolution.
# Everything else requires X-Tenant-ID.
_EXEMPT_EXACT = {
    "/",
    "/health",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/auth/refresh",
    "/api/v1/auth/me",
    "/api/v1/auth/lookup",
    "/docs",
    "/redoc",
    "/openapi.json",
}

_EXEMPT_PATTERNS = [
    # Invitation accept flow — public, token-based
    re.compile(r"^/api/v1/auth/invitations/[^/]+(/accept)?$"),
    # Superadmin routes — no tenant context
    re.compile(r"^/api/v1/superadmin/"),
    # Worker tenant listing — cross-tenant, no tenant context needed
    re.compile(r"^/api/v1/worker/tenants$"),
]


def _is_exempt(path: str) -> bool:
    if path in _EXEMPT_EXACT:
        return True
    return any(p.match(path) for p in _EXEMPT_PATTERNS)


def _tenant_error_response(detail: str, status_code: int) -> Response:
    return Response(
        content=json.dumps({"detail": detail}),
        status_code=status_code,
        media_type="application/json",
    )


def _attach_tenant_context(request: Request, tenant_id: str) -> Response | None:
    tenant = tenant_repository.get_by_id(tenant_id)
    if tenant is None:
        return _tenant_error_response(f"Tenant '{tenant_id}' not found", 404)

    if tenant.status != "active":
        return _tenant_error_response("Tenant is inactive", 403)

    request.state.tenant_id = tenant.id
    request.state.tenant_db_name = tenant.db_name
    return None


class TenancyMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next) -> Response:
        path = request.url.path
        tenant_id = request.headers.get("X-Tenant-ID")

        if _is_exempt(path):
            if tenant_id:
                tenant_error = _attach_tenant_context(request, tenant_id)
                if tenant_error is not None:
                    return tenant_error
            return await call_next(request)

        if not tenant_id:
            return _tenant_error_response("X-Tenant-ID header is required", 400)

        tenant_error = _attach_tenant_context(request, tenant_id)
        if tenant_error is not None:
            return tenant_error

        return await call_next(request)
