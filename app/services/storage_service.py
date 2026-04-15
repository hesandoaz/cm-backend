import logging
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import boto3
from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from app.core.settings import get_settings

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    pass


@lru_cache
def get_s3_client() -> BaseClient:
    settings = get_settings()
    if not all(
        [
            settings.aws_access_key_id,
            settings.aws_secret_access_key,
            settings.aws_default_region,
            settings.aws_bucket,
        ]
    ):
        raise StorageError("AWS S3 settings are incomplete")

    return boto3.client(
        "s3",
        aws_access_key_id=settings.aws_access_key_id,
        aws_secret_access_key=settings.aws_secret_access_key,
        region_name= settings.aws_default_region,                #"ap-northeast-2"                     
    )


class StorageService:
    def upload_bytes(
        self,
        *,
        tenant_id: str,
        project_id: str,
        folder_path: str,
        file_name: str,
        content_type: str,
        payload: bytes,
    ) -> str:
        settings = get_settings()
        object_key = self._build_object_key(tenant_id=tenant_id, project_id=project_id, folder_path=folder_path, file_name=file_name)

        try:
            get_s3_client().put_object(
                Bucket=settings.aws_bucket,
                Key=object_key,
                Body=payload,
                ContentType=content_type,
            )
        except (BotoCoreError, ClientError) as exc:
            logger.exception("S3 upload failed: %s", exc)
            raise StorageError("Unable to upload file to S3") from exc

        return object_key

    def generate_presigned_get_url(
        self,
        *,
        object_key: str,
        file_name: str,
        content_disposition: str,
        expires_in: int = 900,
    ) -> str:
        settings = get_settings()

        try:
            return get_s3_client().generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": settings.aws_bucket,
                    "Key": object_key,
                    "ResponseContentDisposition": self._build_content_disposition(
                        content_disposition=content_disposition,
                        file_name=file_name,
                    ),
                },
                ExpiresIn=expires_in,
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("Unable to generate file access URL") from exc

    def delete_object(self, *, object_key: str) -> None:
        settings = get_settings()
        try:
            get_s3_client().delete_object(Bucket=settings.aws_bucket, Key=object_key)
        except (BotoCoreError, ClientError) as exc:
            logger.exception("S3 delete failed: %s", exc)
            raise StorageError("Unable to delete file from S3") from exc

    @staticmethod
    def _build_object_key(*, tenant_id: str, project_id: str, folder_path: str, file_name: str) -> str:
        normalized_folder = folder_path.strip("/").replace(" ", "_")
        sanitized_name = Path(file_name).name.replace(" ", "_")
        return f"tenants/{tenant_id}/projects/{project_id}/{normalized_folder}/{sanitized_name}"

    @staticmethod
    def _build_content_disposition(*, content_disposition: str, file_name: str) -> str:
        safe_name = Path(file_name).name or "download"
        ascii_fallback = safe_name.encode("ascii", "ignore").decode("ascii").strip()
        ascii_fallback = ascii_fallback.replace("\\", "_").replace('"', "_")

        if not ascii_fallback:
            suffix = Path(safe_name).suffix
            ascii_fallback = f"download{suffix}" if suffix else "download"

        encoded_name = quote(safe_name, safe="")
        return f"{content_disposition}; filename=\"{ascii_fallback}\"; filename*=UTF-8''{encoded_name}"


storage_service = StorageService()
