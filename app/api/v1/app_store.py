import uuid

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.api.v1.authz import get_current_user_claims, CurrentUserClaims, enforce_project_access_path
from app.api.v1.deps import get_tenant_db
from app.models.auth import Role
from app.db.tenant_models import ProjectAppTable
from app.repositories.app_store_repository import app_store_repository
from app.schemas.app_store import ToggleAppRequest

# Static app registry — matches the mockup app IDs
APP_REGISTRY = {
    "report": {"name": "AI Report Generator", "category": "document_creation"},
    "qa": {"name": "Project AI Assistant", "category": "document_creation"},
    "checklist": {"name": "Checklist Extractor", "category": "analysis_review"},
    "rfi": {"name": "RFI Review Assistant", "category": "analysis_review"},
    "translator": {"name": "Multilingual Document Converter", "category": "translation_conversion"},
    "compare": {"name": "Document Comparison / Data Extraction", "category": "analysis_review"},
    "compliance": {"name": "Regulatory Review Assistant", "category": "analysis_review"},
    "cad": {"name": "Automatic Drawing Analysis", "category": "doaz_solution"},
    "quantity": {"name": "Quantity Takeoff Assistant", "category": "doaz_solution"},
    "risk": {"name": "Risk Assessment Generator", "category": "analysis_review"},
}

router = APIRouter(prefix="/apps", tags=["app-store"])


@router.get("/project/{project_id}")
async def list_project_apps(
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
):
    try:
        rows = app_store_repository.list_by_project(project_id, db)
        enabled_map = {r.app_id: r for r in rows}
    except Exception:
        # Table may not exist yet (migration pending) — return all disabled
        db.rollback()
        enabled_map = {}

    result = []
    for app_id, meta in APP_REGISTRY.items():
        row = enabled_map.get(app_id)
        result.append({
            "app_id": app_id,
            "name": meta["name"],
            "category": meta["category"],
            "enabled": row.enabled if row else False,
        })
    return result


@router.put("/project/{project_id}/{app_id}")
async def toggle_project_app(
    request: ToggleAppRequest,
    project_id: str = Path(...),
    app_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
):
    if claims.role not in (Role.ADMIN, Role.SUPERADMIN, Role.PROJECT_MANAGER):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only admin or project manager can toggle apps",
        )
    if app_id not in APP_REGISTRY:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown app")

    try:
        row = app_store_repository.upsert(
            id=str(uuid.uuid4()),
            project_id=project_id,
            app_id=app_id,
            enabled=request.enabled,
            enabled_by=claims.user_id,
            db=db,
        )
        return {
            "app_id": row.app_id,
            "project_id": row.project_id,
            "enabled": row.enabled,
        }
    except Exception as exc:
        db.rollback()
        # Table may not exist — try creating it and retry
        try:
            from app.db.tenant_base import TenantBase
            TenantBase.metadata.create_all(bind=db.get_bind(), tables=[ProjectAppTable.__table__])
            row = app_store_repository.upsert(
                id=str(uuid.uuid4()),
                project_id=project_id,
                app_id=app_id,
                enabled=request.enabled,
                enabled_by=claims.user_id,
                db=db,
            )
            return {
                "app_id": row.app_id,
                "project_id": row.project_id,
                "enabled": row.enabled,
            }
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to toggle app. The database migration may be pending.",
            ) from exc
