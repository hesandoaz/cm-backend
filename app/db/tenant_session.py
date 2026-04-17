import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse, urlunparse

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.settings import get_settings
from app.db.session import _normalize_sync_url

_engine_cache: dict[str, Engine] = {}
_cache_lock = threading.Lock()


def _build_tenant_db_url(tenant_db_name: str) -> str:
    settings = get_settings()
    parsed = urlparse(_normalize_sync_url(settings.database_url))

    if parsed.scheme.startswith("sqlite"):
        current_path = Path(parsed.path)
        suffix = current_path.suffix or ".db"
        tenant_path = current_path.with_name(f"{tenant_db_name}{suffix}")
        return urlunparse(parsed._replace(path=str(tenant_path)))

    # Replace the database name (last path segment) with the tenant DB name
    new_path = "/" + tenant_db_name
    new_parsed = parsed._replace(path=new_path)
    return urlunparse(new_parsed)


def get_tenant_engine(tenant_db_name: str) -> Engine:
    with _cache_lock:
        url = _build_tenant_db_url(tenant_db_name)
        if url not in _engine_cache:
            engine_kwargs: dict = {
                "future": True,
                "pool_pre_ping": True,
            }
            if url.startswith("sqlite"):
                engine_kwargs["connect_args"] = {"check_same_thread": False}
            _engine_cache[url] = create_engine(
                url,
                **engine_kwargs,
            )
        return _engine_cache[url]


def get_tenant_session_factory(tenant_db_name: str) -> sessionmaker:
    engine = get_tenant_engine(tenant_db_name)
    return sessionmaker(bind=engine, autocommit=False, autoflush=False, expire_on_commit=False)


@contextmanager
def tenant_session_scope(tenant_db_name: str) -> Iterator[Session]:
    session = get_tenant_session_factory(tenant_db_name)()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def reset_tenant_session_state() -> None:
    with _cache_lock:
        for engine in _engine_cache.values():
            engine.dispose()
        _engine_cache.clear()
