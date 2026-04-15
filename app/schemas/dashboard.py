from datetime import datetime
from pydantic import BaseModel


class ActivityItem(BaseModel):
    type: str  # "document_uploaded" | "document_completed" | "document_failed" | "chat_started"
    label: str
    timestamp: datetime


class AlertItem(BaseModel):
    type: str  # "warning" | "danger" | "info" | "success"
    title: str
    body: str
    timestamp: datetime


class BoardColumnProgress(BaseModel):
    id: str
    label: str
    color: str
    count: int


class BoardProgress(BaseModel):
    board_id: str
    board_name: str
    total_tasks: int
    completed_tasks: int
    overall_pct: int
    columns: list[BoardColumnProgress]


class DashboardSummaryResponse(BaseModel):
    doc_count: int
    processing_count: int
    failed_count: int
    chat_thread_count: int
    recent_activity: list[ActivityItem]
    alerts: list[AlertItem]
    boards: list[BoardProgress] = []
