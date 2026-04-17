from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "CM-AI API"
    environment: str = "development"
    root_path: str = ""
    api_v1_prefix: str = "/api/v1"
    database_url: str = "sqlite:///./cm_ai.db"

    jwt_secret_key: str = "change-me-in-env"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7

    refresh_cookie_name: str = "cm_ai_refresh_token"
    refresh_cookie_secure: bool = True
    refresh_cookie_samesite: str = "none"
    web_app_base_url: str = "http://localhost:3000"
    cors_allowed_origins: str = "http://localhost:3000,http://127.0.0.1:3000"
    cors_allow_methods: str = "GET,POST,PUT,PATCH,DELETE,OPTIONS"
    cors_allow_headers: str = "Authorization,Content-Type,X-Tenant-ID"
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_default_region: str = ""
    aws_bucket: str = ""
    worker_service_token: str = "change-me-worker-token"
    worker_claim_lease_minutes: int = 15

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
