from datetime import date, datetime

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Kanban Column
# ---------------------------------------------------------------------------

class KanbanColumn(BaseModel):
    id: str
    label: str
    color: str
    progress: int = 0  # 0-100, auto-set when task moves to this column


DEFAULT_KANBAN_COLUMNS: list[dict] = [
    {"id": "todo", "label": "To-Do", "color": "#dc2626", "progress": 0},
    {"id": "in_progress", "label": "In Progress", "color": "#3b82f6", "progress": 33},
    {"id": "under_review", "label": "Under Review", "color": "#f59e0b", "progress": 67},
    {"id": "completed", "label": "Completed", "color": "#10b981", "progress": 100},
]


# ---------------------------------------------------------------------------
# Task Board
# ---------------------------------------------------------------------------

class BoardCreateRequest(BaseModel):
    name: str
    board_type: str = "custom"  # work_management | document_receipt | safety_inspection | custom
    kanban_columns: list[KanbanColumn] | None = None


class BoardUpdateRequest(BaseModel):
    name: str | None = None
    sort_order: int | None = None
    is_favorite: bool | None = None
    kanban_columns: list[KanbanColumn] | None = None


class BoardSummary(BaseModel):
    id: str
    project_id: str
    name: str
    board_type: str
    sort_order: int
    is_favorite: bool = False
    kanban_columns: list[KanbanColumn] = Field(default_factory=list)
    task_count: int = 0
    created_by: str
    created_at: datetime
    updated_at: datetime


class BoardListResponse(BaseModel):
    boards: list[BoardSummary]


# ---------------------------------------------------------------------------
# Task Group
# ---------------------------------------------------------------------------

class GroupCreateRequest(BaseModel):
    name: str
    sort_order: int = 0


class GroupUpdateRequest(BaseModel):
    name: str | None = None
    sort_order: int | None = None


class GroupSummary(BaseModel):
    id: str
    board_id: str
    name: str
    sort_order: int
    created_at: datetime


# ---------------------------------------------------------------------------
# Task Dependency
# ---------------------------------------------------------------------------

class DependencyCreateRequest(BaseModel):
    source_task_id: str
    dependency_type: str = "FS"  # FS | FF | SS | SF
    lag_days: float = 0


class DependencyResponse(BaseModel):
    id: str
    source_task_id: str
    target_task_id: str
    dependency_type: str
    lag_days: float
    created_at: datetime


# ---------------------------------------------------------------------------
# Task
# ---------------------------------------------------------------------------

class TaskCreateRequest(BaseModel):
    name: str
    group_id: str | None = None
    task_type: str = "task"  # task | milestone
    status: str = "todo"  # todo | in_progress | under_review | completed
    assignee_id: str | None = None
    priority: str = "medium"  # urgent | high | medium | low
    start_date: date | None = None
    end_date: date | None = None
    regulation: str | None = None
    document_id: str | None = None


class TaskUpdateRequest(BaseModel):
    name: str | None = None
    group_id: str | None = Field(default=None)
    task_type: str | None = None
    status: str | None = None
    assignee_id: str | None = Field(default=None)
    priority: str | None = None
    start_date: date | None = Field(default=None)
    end_date: date | None = Field(default=None)
    progress: int | None = None
    regulation: str | None = Field(default=None)
    document_id: str | None = Field(default=None)
    sort_order: int | None = None


class TaskReorderRequest(BaseModel):
    task_ids: list[str]


class TaskBatchUpdateRequest(BaseModel):
    task_ids: list[str]
    status: str | None = None
    assignee_id: str | None = None
    priority: str | None = None


class TaskResponse(BaseModel):
    id: str
    board_id: str
    group_id: str | None
    project_id: str
    wbs: str | None
    name: str
    task_type: str
    status: str
    assignee_id: str | None
    assignee_name: str | None = None
    assignee_avatar_color: str | None = None
    priority: str
    start_date: date | None
    end_date: date | None
    progress: int
    baseline_planned_start: date | None
    baseline_planned_end: date | None
    is_critical: bool
    slack_days: float | None
    regulation: str | None
    document_id: str | None
    sort_order: int
    comment_count: int = 0
    predecessors: list[DependencyResponse] = Field(default_factory=list)
    created_by: str
    created_at: datetime
    updated_at: datetime


class TaskListResponse(BaseModel):
    tasks: list[TaskResponse]
    groups: list[GroupSummary]


# ---------------------------------------------------------------------------
# Task Comment
# ---------------------------------------------------------------------------

class CommentCreateRequest(BaseModel):
    content: str


class CommentResponse(BaseModel):
    id: str
    task_id: str
    user_id: str
    user_name: str | None = None
    user_avatar_color: str | None = None
    content: str
    created_at: datetime
    updated_at: datetime


class CommentListResponse(BaseModel):
    comments: list[CommentResponse]


# ---------------------------------------------------------------------------
# Board Share
# ---------------------------------------------------------------------------

class ShareCreateRequest(BaseModel):
    permissions: str = "view"
    expires_in_days: int | None = None


class ShareResponse(BaseModel):
    id: str
    board_id: str
    share_token: str
    permissions: str
    expires_at: datetime | None
    created_by: str
    created_at: datetime


# ---------------------------------------------------------------------------
# Critical Path
# ---------------------------------------------------------------------------

class CriticalPathResponse(BaseModel):
    critical_task_ids: list[str]
    total_tasks: int
    critical_count: int


# ---------------------------------------------------------------------------
# Board Detail (full board with groups + tasks)
# ---------------------------------------------------------------------------

class BoardDetailResponse(BaseModel):
    id: str
    project_id: str
    name: str
    board_type: str
    sort_order: int
    is_favorite: bool = False
    kanban_columns: list[KanbanColumn] = Field(default_factory=list)
    groups: list[GroupSummary]
    tasks: list[TaskResponse]
    created_by: str
    created_at: datetime
    updated_at: datetime
