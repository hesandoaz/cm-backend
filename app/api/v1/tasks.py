import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Path, Query, status
from sqlalchemy.orm import Session

from app.api.v1.authz import (
    CurrentUserClaims,
    enforce_project_access_path,
    get_current_user_claims,
)
from app.api.v1.deps import get_tenant_db
from app.repositories.task_repository import task_repository
from app.services.task_service import task_service
from app.services.notification_service import send_notification
from app.schemas.task import (
    BoardCreateRequest,
    BoardDetailResponse,
    BoardListResponse,
    BoardSummary,
    BoardUpdateRequest,
    KanbanColumn,
    CommentCreateRequest,
    CommentListResponse,
    CommentResponse,
    CriticalPathResponse,
    DependencyCreateRequest,
    DependencyResponse,
    GroupCreateRequest,
    GroupSummary,
    GroupUpdateRequest,
    ShareCreateRequest,
    ShareResponse,
    TaskBatchUpdateRequest,
    TaskCreateRequest,
    TaskListResponse,
    TaskReorderRequest,
    TaskResponse,
    TaskUpdateRequest,
)

router = APIRouter(prefix="/projects/{project_id}", tags=["tasks"])


# ── helpers ──────────────────────────────────────────────────────────────

def _build_user_map(db: Session, user_ids: list[str]) -> dict[str, dict]:
    """Batch-fetch user info for a list of user IDs. Returns {user_id: {name, avatar_color}}."""
    if not user_ids:
        return {}
    from app.db.tenant_models import UserTable
    from sqlalchemy import select
    rows = db.execute(
        select(UserTable.id, UserTable.name, UserTable.avatar_color)
        .where(UserTable.id.in_(user_ids))
    ).all()
    return {r.id: {"name": r.name, "avatar_color": r.avatar_color} for r in rows}


def _task_to_response(task, comment_count: int = 0, user_map: dict | None = None) -> TaskResponse:
    predecessors = [
        DependencyResponse(
            id=dep.id,
            source_task_id=dep.source_task_id,
            target_task_id=dep.target_task_id,
            dependency_type=dep.dependency_type,
            lag_days=dep.lag_days,
            created_at=dep.created_at,
        )
        for dep in (task.dependencies_as_target or [])
    ]
    assignee_info = (user_map or {}).get(task.assignee_id) if task.assignee_id else None
    return TaskResponse(
        id=task.id,
        board_id=task.board_id,
        group_id=task.group_id,
        project_id=task.project_id,
        wbs=task.wbs,
        name=task.name,
        task_type=task.task_type,
        status=task.status,
        assignee_id=task.assignee_id,
        assignee_name=assignee_info["name"] if assignee_info else None,
        assignee_avatar_color=assignee_info["avatar_color"] if assignee_info else None,
        priority=task.priority,
        start_date=task.start_date,
        end_date=task.end_date,
        progress=task.progress,
        baseline_planned_start=task.baseline_planned_start,
        baseline_planned_end=task.baseline_planned_end,
        is_critical=task.is_critical,
        slack_days=task.slack_days,
        regulation=task.regulation,
        document_id=task.document_id,
        sort_order=task.sort_order,
        comment_count=comment_count,
        predecessors=predecessors,
        created_by=task.created_by,
        created_at=task.created_at,
        updated_at=task.updated_at,
    )


def _kanban_columns(board) -> list[KanbanColumn]:
    return [KanbanColumn(**c) for c in (board.kanban_columns or [])]


def _board_summary(board, task_count: int = 0) -> BoardSummary:
    return BoardSummary(
        id=board.id,
        project_id=board.project_id,
        name=board.name,
        board_type=board.board_type,
        sort_order=board.sort_order,
        is_favorite=board.is_favorite,
        kanban_columns=_kanban_columns(board),
        task_count=task_count,
        created_by=board.created_by,
        created_at=board.created_at,
        updated_at=board.updated_at,
    )


def _group_to_response(group) -> GroupSummary:
    return GroupSummary(
        id=group.id,
        board_id=group.board_id,
        name=group.name,
        sort_order=group.sort_order,
        created_at=group.created_at,
    )


# ══════════════════════════════════════════════════════════════════════════
# BOARDS
# ══════════════════════════════════════════════════════════════════════════

@router.get("/boards", response_model=BoardListResponse)
def list_boards(
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> BoardListResponse:
    boards = task_repository.list_boards(db=db, project_id=project_id)
    counts = task_repository.count_tasks_per_board(db=db, project_id=project_id)
    return BoardListResponse(
        boards=[_board_summary(b, counts.get(b.id, 0)) for b in boards]
    )


@router.post("/boards", response_model=BoardSummary, status_code=status.HTTP_201_CREATED)
def create_board(
    payload: BoardCreateRequest,
    project_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> BoardSummary:
    columns = [c.model_dump() for c in payload.kanban_columns] if payload.kanban_columns else None
    board = task_repository.create_board(
        db=db,
        project_id=project_id,
        name=payload.name.strip(),
        board_type=payload.board_type,
        created_by=claims.user_id,
        kanban_columns=columns,
    )
    return _board_summary(board, 0)


@router.get("/boards/{board_id}", response_model=BoardDetailResponse)
def get_board(
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> BoardDetailResponse:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    groups = task_repository.list_groups(db=db, board_id=board_id)
    tasks = task_repository.list_tasks(db=db, board_id=board_id)
    task_ids = [t.id for t in tasks]
    comment_counts = task_repository.count_comments(db=db, task_ids=task_ids)
    assignee_ids = list({t.assignee_id for t in tasks if t.assignee_id})
    user_map = _build_user_map(db, assignee_ids)
    return BoardDetailResponse(
        id=board.id,
        project_id=board.project_id,
        name=board.name,
        board_type=board.board_type,
        sort_order=board.sort_order,
        is_favorite=board.is_favorite,
        kanban_columns=_kanban_columns(board),
        groups=[_group_to_response(g) for g in groups],
        tasks=[_task_to_response(t, comment_counts.get(t.id, 0), user_map) for t in tasks],
        created_by=board.created_by,
        created_at=board.created_at,
        updated_at=board.updated_at,
    )


@router.patch("/boards/{board_id}", response_model=BoardSummary)
def update_board(
    payload: BoardUpdateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> BoardSummary:
    columns = None
    if payload.kanban_columns is not None:
        # Auto-calculate progress: evenly distribute 0-100 across columns
        n = len(payload.kanban_columns)
        auto_cols = []
        for i, c in enumerate(payload.kanban_columns):
            progress = round((i / max(n - 1, 1)) * 100) if n > 1 else 0
            auto_cols.append({**c.model_dump(), "progress": progress})
        columns = auto_cols
    board = task_repository.update_board(
        db=db,
        board_id=board_id,
        name=payload.name,
        sort_order=payload.sort_order,
        is_favorite=payload.is_favorite,
        kanban_columns=columns,
    )
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    # Re-apply progress to all tasks based on their current status column
    if columns is not None:
        col_progress = {c["id"]: c["progress"] for c in columns}
        tasks_in_board = task_repository.list_tasks(db=db, board_id=board_id)
        for t in tasks_in_board:
            if t.status in col_progress:
                t.progress = col_progress[t.status]
        db.flush()
    count = len(task_repository.list_tasks(db=db, board_id=board_id))
    return _board_summary(board, count)


@router.delete("/boards/{board_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_board(
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    task_repository.delete_board(db=db, board_id=board_id)


# ══════════════════════════════════════════════════════════════════════════
# GROUPS
# ══════════════════════════════════════════════════════════════════════════

@router.post("/boards/{board_id}/groups", response_model=GroupSummary, status_code=status.HTTP_201_CREATED)
def create_group(
    payload: GroupCreateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> GroupSummary:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    group = task_repository.create_group(
        db=db, board_id=board_id, name=payload.name.strip(), sort_order=payload.sort_order
    )
    return _group_to_response(group)


@router.patch("/boards/{board_id}/groups/{group_id}", response_model=GroupSummary)
def update_group(
    payload: GroupUpdateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    group_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> GroupSummary:
    group = task_repository.update_group(
        db=db, group_id=group_id, name=payload.name, sort_order=payload.sort_order
    )
    if group is None or group.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    return _group_to_response(group)


@router.delete("/boards/{board_id}/groups/{group_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_group(
    project_id: str = Path(...),
    board_id: str = Path(...),
    group_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    group = task_repository.get_group(db=db, group_id=group_id)
    if group is None or group.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Group not found")
    task_repository.delete_group(db=db, group_id=group_id)


# ══════════════════════════════════════════════════════════════════════════
# TASKS
# ══════════════════════════════════════════════════════════════════════════

@router.get("/boards/{board_id}/tasks", response_model=TaskListResponse)
def list_tasks(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_status: str | None = Query(None, alias="status"),
    assignee_id: str | None = Query(None),
    group_id: str | None = Query(None),
    priority: str | None = Query(None),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> TaskListResponse:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    tasks = task_repository.list_tasks(
        db=db,
        board_id=board_id,
        status=task_status,
        assignee_id=assignee_id,
        group_id=group_id,
        priority=priority,
    )
    groups = task_repository.list_groups(db=db, board_id=board_id)
    task_ids = [t.id for t in tasks]
    comment_counts = task_repository.count_comments(db=db, task_ids=task_ids)
    assignee_ids = list({t.assignee_id for t in tasks if t.assignee_id})
    user_map = _build_user_map(db, assignee_ids)
    return TaskListResponse(
        tasks=[_task_to_response(t, comment_counts.get(t.id, 0), user_map) for t in tasks],
        groups=[_group_to_response(g) for g in groups],
    )


@router.post("/boards/{board_id}/tasks", response_model=TaskResponse, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: TaskCreateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> TaskResponse:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    task = task_repository.create_task(
        db=db,
        board_id=board_id,
        project_id=project_id,
        name=payload.name.strip(),
        group_id=payload.group_id,
        task_type=payload.task_type,
        status=payload.status,
        assignee_id=payload.assignee_id,
        priority=payload.priority,
        start_date=payload.start_date,
        end_date=payload.end_date,
        regulation=payload.regulation,
        document_id=payload.document_id,
        created_by=claims.user_id,
    )
    task_service.regenerate_wbs(db=db, board_id=board_id)
    # Re-fetch to get updated WBS
    task = task_repository.get_task(db=db, task_id=task.id)
    # Notify assignee if task is assigned to someone else
    if task.assignee_id and task.assignee_id != claims.user_id:
        send_notification(
            db=db, user_id=task.assignee_id, type="info",
            title=f"Task assigned: {task.name}",
            link=f"/projects/{project_id}/tasks",
        )
    um = _build_user_map(db, [task.assignee_id] if task.assignee_id else [])
    return _task_to_response(task, user_map=um)


@router.get("/boards/{board_id}/tasks/{task_id}", response_model=TaskResponse)
def get_task(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> TaskResponse:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    comments = task_repository.count_comments(db=db, task_ids=[task_id])
    um = _build_user_map(db, [task.assignee_id] if task.assignee_id else [])
    return _task_to_response(task, comments.get(task_id, 0), um)


@router.patch("/boards/{board_id}/tasks/{task_id}", response_model=TaskResponse)
def update_task(
    payload: TaskUpdateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> TaskResponse:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    fields = payload.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No fields to update")
    old_assignee = task.assignee_id
    # Auto-progress: when status changes, set progress from kanban column config
    if "status" in fields and "progress" not in fields:
        board = task_repository.get_board(db=db, board_id=board_id)
        if board and board.kanban_columns:
            for col in board.kanban_columns:
                if col.get("id") == fields["status"]:
                    fields["progress"] = col["progress"]
                    break
    task = task_repository.update_task(db=db, task_id=task_id, **fields)
    if "group_id" in fields or "sort_order" in fields or "task_type" in fields:
        task_service.regenerate_wbs(db=db, board_id=board_id)
        task = task_repository.get_task(db=db, task_id=task_id)
    # Notify new assignee if assignee changed to someone else
    new_assignee = fields.get("assignee_id")
    if new_assignee and new_assignee != claims.user_id and new_assignee != old_assignee:
        send_notification(
            db=db, user_id=new_assignee, type="info",
            title=f"Task assigned: {task.name}",
            link=f"/projects/{project_id}/tasks",
        )
    comments = task_repository.count_comments(db=db, task_ids=[task_id])
    um = _build_user_map(db, [task.assignee_id] if task.assignee_id else [])
    return _task_to_response(task, comments.get(task_id, 0), um)


@router.delete("/boards/{board_id}/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    task_repository.delete_task(db=db, task_id=task_id)
    task_service.regenerate_wbs(db=db, board_id=board_id)


@router.post("/boards/{board_id}/tasks/reorder", status_code=status.HTTP_204_NO_CONTENT)
def reorder_tasks(
    payload: TaskReorderRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    task_repository.reorder_tasks(db=db, task_ids=payload.task_ids)
    task_service.regenerate_wbs(db=db, board_id=board_id)


@router.patch("/boards/{board_id}/tasks/batch", response_model=TaskListResponse)
def batch_update_tasks(
    payload: TaskBatchUpdateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> TaskListResponse:
    tasks = task_repository.batch_update_tasks(
        db=db,
        task_ids=payload.task_ids,
        status=payload.status,
        assignee_id=payload.assignee_id,
        priority=payload.priority,
    )
    groups = task_repository.list_groups(db=db, board_id=board_id)
    task_ids = [t.id for t in tasks]
    comment_counts = task_repository.count_comments(db=db, task_ids=task_ids)
    assignee_ids = list({t.assignee_id for t in tasks if t.assignee_id})
    user_map = _build_user_map(db, assignee_ids)
    return TaskListResponse(
        tasks=[_task_to_response(t, comment_counts.get(t.id, 0), user_map) for t in tasks],
        groups=[_group_to_response(g) for g in groups],
    )


# ══════════════════════════════════════════════════════════════════════════
# DEPENDENCIES & CRITICAL PATH
# ══════════════════════════════════════════════════════════════════════════

@router.post(
    "/boards/{board_id}/tasks/{task_id}/dependencies",
    response_model=DependencyResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_dependency(
    payload: DependencyCreateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> DependencyResponse:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    source = task_repository.get_task(db=db, task_id=payload.source_task_id)
    if source is None or source.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Source task not found in this board")
    dep = task_repository.create_dependency(
        db=db,
        source_task_id=payload.source_task_id,
        target_task_id=task_id,
        dependency_type=payload.dependency_type,
        lag_days=payload.lag_days,
    )
    # Recalculate critical path after adding dependency
    task_service.calculate_critical_path(db=db, board_id=board_id)
    return DependencyResponse(
        id=dep.id,
        source_task_id=dep.source_task_id,
        target_task_id=dep.target_task_id,
        dependency_type=dep.dependency_type,
        lag_days=dep.lag_days,
        created_at=dep.created_at,
    )


@router.delete(
    "/boards/{board_id}/tasks/{task_id}/dependencies/{dep_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_dependency(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    dep_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    dep = task_repository.get_dependency(db=db, dep_id=dep_id)
    if dep is None or dep.target_task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Dependency not found")
    task_repository.delete_dependency(db=db, dep_id=dep_id)
    task_service.calculate_critical_path(db=db, board_id=board_id)


@router.get("/boards/{board_id}/critical-path", response_model=CriticalPathResponse)
def get_critical_path(
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> CriticalPathResponse:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    critical_ids = task_service.calculate_critical_path(db=db, board_id=board_id)
    tasks = task_repository.list_tasks(db=db, board_id=board_id)
    return CriticalPathResponse(
        critical_task_ids=critical_ids,
        total_tasks=len(tasks),
        critical_count=len(critical_ids),
    )


# ══════════════════════════════════════════════════════════════════════════
# BASELINE
# ══════════════════════════════════════════════════════════════════════════

@router.post("/boards/{board_id}/baseline", status_code=status.HTTP_200_OK)
def save_baseline(
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> dict:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    count = task_repository.save_baseline(db=db, board_id=board_id)
    return {"message": f"Baseline saved for {count} tasks"}


# ══════════════════════════════════════════════════════════════════════════
# COMMENTS
# ══════════════════════════════════════════════════════════════════════════

@router.get("/boards/{board_id}/tasks/{task_id}/comments", response_model=CommentListResponse)
def list_comments(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> CommentListResponse:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    comments = task_repository.list_comments(db=db, task_id=task_id)
    comment_user_ids = list({c.user_id for c in comments})
    user_map = _build_user_map(db, comment_user_ids)
    return CommentListResponse(
        comments=[
            CommentResponse(
                id=c.id,
                task_id=c.task_id,
                user_id=c.user_id,
                user_name=user_map.get(c.user_id, {}).get("name"),
                user_avatar_color=user_map.get(c.user_id, {}).get("avatar_color"),
                content=c.content,
                created_at=c.created_at,
                updated_at=c.updated_at,
            )
            for c in comments
        ]
    )


@router.post(
    "/boards/{board_id}/tasks/{task_id}/comments",
    response_model=CommentResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_comment(
    payload: CommentCreateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> CommentResponse:
    task = task_repository.get_task(db=db, task_id=task_id)
    if task is None or task.board_id != board_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    comment = task_repository.create_comment(
        db=db, task_id=task_id, user_id=claims.user_id, content=payload.content.strip()
    )
    user_map = _build_user_map(db, [claims.user_id])
    user_info = user_map.get(claims.user_id, {})
    return CommentResponse(
        id=comment.id,
        task_id=comment.task_id,
        user_id=comment.user_id,
        user_name=user_info.get("name"),
        user_avatar_color=user_info.get("avatar_color"),
        content=comment.content,
        created_at=comment.created_at,
        updated_at=comment.updated_at,
    )


@router.delete(
    "/boards/{board_id}/tasks/{task_id}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_comment(
    project_id: str = Path(...),
    board_id: str = Path(...),
    task_id: str = Path(...),
    comment_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> None:
    comment = task_repository.get_comment(db=db, comment_id=comment_id)
    if comment is None or comment.task_id != task_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Comment not found")
    task_repository.delete_comment(db=db, comment_id=comment_id)


# ══════════════════════════════════════════════════════════════════════════
# SHARING
# ══════════════════════════════════════════════════════════════════════════

@router.post("/boards/{board_id}/share", response_model=ShareResponse, status_code=status.HTTP_201_CREATED)
def create_share(
    payload: ShareCreateRequest,
    project_id: str = Path(...),
    board_id: str = Path(...),
    claims: CurrentUserClaims = Depends(enforce_project_access_path),
    db: Session = Depends(get_tenant_db),
) -> ShareResponse:
    board = task_repository.get_board(db=db, board_id=board_id)
    if board is None or board.project_id != project_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    token = secrets.token_urlsafe(32)
    expires_at = None
    if payload.expires_in_days:
        expires_at = datetime.now(UTC) + timedelta(days=payload.expires_in_days)
    share = task_repository.create_share(
        db=db,
        board_id=board_id,
        share_token=token,
        permissions=payload.permissions,
        expires_at=expires_at,
        created_by=claims.user_id,
    )
    return ShareResponse(
        id=share.id,
        board_id=share.board_id,
        share_token=share.share_token,
        permissions=share.permissions,
        expires_at=share.expires_at,
        created_by=share.created_by,
        created_at=share.created_at,
    )


# ══════════════════════════════════════════════════════════════════════════
# PUBLIC SHARED BOARD (no auth)
# ══════════════════════════════════════════════════════════════════════════

shared_router = APIRouter(prefix="/shared", tags=["shared"])


@shared_router.get("/boards/{share_token}", response_model=BoardDetailResponse)
def get_shared_board(
    share_token: str = Path(...),
    db: Session = Depends(get_tenant_db),
) -> BoardDetailResponse:
    share = task_repository.get_share_by_token(db=db, share_token=share_token)
    if share is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Shared board not found")
    if share.expires_at and share.expires_at < datetime.now(UTC):
        raise HTTPException(status_code=status.HTTP_410_GONE, detail="Share link has expired")
    board = task_repository.get_board(db=db, board_id=share.board_id)
    if board is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Board not found")
    groups = task_repository.list_groups(db=db, board_id=board.id)
    tasks = task_repository.list_tasks(db=db, board_id=board.id)
    task_ids = [t.id for t in tasks]
    comment_counts = task_repository.count_comments(db=db, task_ids=task_ids)
    assignee_ids = list({t.assignee_id for t in tasks if t.assignee_id})
    user_map = _build_user_map(db, assignee_ids)
    return BoardDetailResponse(
        id=board.id,
        project_id=board.project_id,
        name=board.name,
        board_type=board.board_type,
        sort_order=board.sort_order,
        is_favorite=board.is_favorite,
        kanban_columns=_kanban_columns(board),
        groups=[_group_to_response(g) for g in groups],
        tasks=[_task_to_response(t, comment_counts.get(t.id, 0), user_map) for t in tasks],
        created_by=board.created_by,
        created_at=board.created_at,
        updated_at=board.updated_at,
    )
