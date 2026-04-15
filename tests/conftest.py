from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.settings import get_settings
from app.db.base import Base
from app.db.bootstrap import bootstrap_seed_data
from app.db.session import get_engine, reset_session_state
from app.db.tenant_session import reset_tenant_session_state
import app.db.models  # noqa: F401


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    database_path = tmp_path / "test_cm_ai.db"

    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    monkeypatch.setenv("JWT_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("WEB_APP_BASE_URL", "http://localhost:3000")
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://localhost:3000")
    monkeypatch.setenv("WORKER_SERVICE_TOKEN", "test-worker-token")
    monkeypatch.setenv("WORKER_CLAIM_LEASE_MINUTES", "15")

    get_settings.cache_clear()
    reset_session_state()
    reset_tenant_session_state()
    Base.metadata.create_all(bind=get_engine())
    bootstrap_seed_data()

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client

    reset_tenant_session_state()
    reset_session_state()
    get_settings.cache_clear()
