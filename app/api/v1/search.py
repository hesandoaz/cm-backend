from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.v1.authz import CurrentUserClaims, get_current_user_claims
from app.api.v1.deps import get_tenant_db
from app.repositories.search_repository import search_repository
from app.schemas.search import GlobalSearchResponse, RecentsResponse

router = APIRouter(prefix="/search", tags=["search"])


@router.get("", response_model=GlobalSearchResponse)
def global_search(
    q: str = Query(..., min_length=1),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> GlobalSearchResponse:
    return search_repository.search(
        db=db,
        query=q,
        user_id=claims.user_id,
        role=claims.role,
    )


@router.get("/recents", response_model=RecentsResponse)
def get_recents(
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> RecentsResponse:
    recent_tasks = search_repository.get_recent_tasks(
        db=db,
        user_id=claims.user_id,
        role=claims.role,
    )
    return RecentsResponse(recent_tasks=recent_tasks)
