from datetime import datetime, UTC
from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.authz import CurrentUserClaims, get_current_user_claims
from app.api.v1.deps import get_tenant_db
from app.db.tenant_models import TaskBoardTable, TaskTable
from app.repositories.document_repository import document_repository
from app.repositories.chat_repository import chat_repository
from app.schemas.dashboard import ActivityItem, AlertItem, BoardColumnProgress, BoardProgress, DashboardSummaryResponse

router = APIRouter(prefix="/dashboard", tags=["dashboard"])


@router.get("/summary", response_model=DashboardSummaryResponse)
def get_dashboard_summary(
    project_id: str | None = Query(default=None),
    claims: CurrentUserClaims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db),
) -> DashboardSummaryResponse:
    # -- counts --
    doc_count = document_repository.count_by_project(db=db, project_id=project_id) if project_id else 0
    processing_count = document_repository.count_processing(db=db, project_id=project_id) if project_id else 0
    failed_count = document_repository.count_by_status(db=db, project_id=project_id, status="failed") if project_id else 0
    chat_thread_count = chat_repository.count_by_user(db=db, user_id=claims.user_id)

    # -- recent activity --
    activity: list[ActivityItem] = []

    if project_id:
        recent_docs = document_repository.list_recent(db=db, project_id=project_id, limit=10)
        for doc in recent_docs:
            if doc.status == "completed":
                activity.append(ActivityItem(
                    type="document_completed",
                    label=doc.file_name,
                    timestamp=doc.updated_at,
                ))
            elif doc.status == "failed":
                activity.append(ActivityItem(
                    type="document_failed",
                    label=doc.file_name,
                    timestamp=doc.updated_at,
                ))
            else:
                activity.append(ActivityItem(
                    type="document_uploaded",
                    label=doc.file_name,
                    timestamp=doc.created_at,
                ))

    recent_chats = chat_repository.list_recent_by_user(db=db, user_id=claims.user_id, limit=5)
    for chat in recent_chats:
        activity.append(ActivityItem(
            type="chat_started",
            label=chat.title,
            timestamp=chat.created_at,
        ))

    activity.sort(key=lambda x: x.timestamp, reverse=True)
    activity = activity[:10]

    # -- alerts (derived from counts, no alert table needed) --
    alerts: list[AlertItem] = []
    now = datetime.now(UTC)

    if processing_count > 0:
        alerts.append(AlertItem(
            type="warning",
            title=f"{processing_count} document{'s' if processing_count != 1 else ''} processing",
            body="Ingestion in progress — results will be available shortly",
            timestamp=now,
        ))

    if failed_count > 0:
        # find the most recently failed doc name for the body
        if project_id:
            failed_docs = [d for d in document_repository.list_recent(db=db, project_id=project_id, limit=20) if d.status == "failed"]
            body = f"{failed_docs[0].file_name} failed to parse" if failed_docs else "Check document status for details"
        else:
            body = "Check document status for details"
        alerts.append(AlertItem(
            type="danger",
            title=f"{failed_count} document{'s' if failed_count != 1 else ''} failed",
            body=body,
            timestamp=now,
        ))

    # -- board progress --
    boards_progress: list[BoardProgress] = []
    if project_id:
        board_rows = db.execute(
            select(TaskBoardTable)
            .where(TaskBoardTable.project_id == project_id)
            .order_by(TaskBoardTable.sort_order)
        ).scalars().all()

        for board in board_rows:
            # Count tasks per status for this board
            status_counts = dict(
                db.execute(
                    select(TaskTable.status, func.count())
                    .where(TaskTable.board_id == board.id)
                    .group_by(TaskTable.status)
                ).all()
            )
            total = sum(status_counts.values())
            completed = status_counts.get("completed", 0)
            overall_pct = round((completed / total) * 100) if total > 0 else 0

            columns: list[BoardColumnProgress] = []
            for col in (board.kanban_columns or []):
                columns.append(BoardColumnProgress(
                    id=col["id"],
                    label=col["label"],
                    color=col["color"],
                    count=status_counts.get(col["id"], 0),
                ))

            boards_progress.append(BoardProgress(
                board_id=board.id,
                board_name=board.name,
                total_tasks=total,
                completed_tasks=completed,
                overall_pct=overall_pct,
                columns=columns,
            ))

    return DashboardSummaryResponse(
        doc_count=doc_count,
        processing_count=processing_count,
        failed_count=failed_count,
        chat_thread_count=chat_thread_count,
        recent_activity=activity,
        alerts=alerts,
        boards=boards_progress,
    )
