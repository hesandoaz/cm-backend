import base64
import hashlib
import hmac
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any

from jose import JWTError, jwt

from app.core.settings import get_settings


class TokenError(ValueError):
    """Raised when a token is invalid for the requested operation."""


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        algorithm, iteration_str, salt_b64, digest_b64 = hashed_password.split("$", 3)
    except ValueError:
        return False

    if algorithm != "pbkdf2_sha256":
        return False

    try:
        iterations = int(iteration_str)
    except ValueError:
        return False

    salt = _b64decode(salt_b64)
    expected_digest = _b64decode(digest_b64)
    computed_digest = hashlib.pbkdf2_hmac(
        "sha256",
        plain_password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(computed_digest, expected_digest)


def hash_password(password: str) -> str:
    iterations = 600_000
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2_sha256${iterations}${_b64encode(salt)}${_b64encode(digest)}"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(encoded: str) -> bytes:
    padding = "=" * (-len(encoded) % 4)
    return base64.urlsafe_b64decode((encoded + padding).encode("ascii"))


def _create_token(payload: dict[str, Any], expires_delta: timedelta) -> str:
    settings = get_settings()
    to_encode = payload.copy()
    expire = datetime.now(UTC) + expires_delta
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)


def create_access_token(
    *,
    subject: str,
    role: str,
    project_ids: list[str],
    tenant_id: str | None = None,
) -> str:
    settings = get_settings()
    payload: dict[str, Any] = {
        "sub": subject,
        "type": "access",
        "role": role,
        "project_ids": project_ids,
    }
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    return _create_token(payload, timedelta(minutes=settings.access_token_expire_minutes))


def create_refresh_token(*, subject: str, token_id: str, tenant_id: str | None = None) -> str:
    settings = get_settings()
    payload: dict[str, Any] = {
        "sub": subject,
        "type": "refresh",
        "jti": token_id,
    }
    if tenant_id is not None:
        payload["tenant_id"] = tenant_id
    return _create_token(payload, timedelta(days=settings.refresh_token_expire_days))


def decode_token(token: str, expected_type: str) -> dict[str, Any]:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret_key, algorithms=[settings.jwt_algorithm])
    except JWTError as exc:
        raise TokenError("Invalid token") from exc

    token_type = payload.get("type")
    if token_type != expected_type:
        raise TokenError("Unexpected token type")

    subject = payload.get("sub")
    if not subject:
        raise TokenError("Token subject is missing")

    return payload
