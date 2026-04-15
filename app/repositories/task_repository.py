import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.tenant_models import (
    TaskBoardShareTable,
    TaskBoardTable,
    TaskCommentTable,
    TaskDependencyTable,
    TaskGroupTable,
    TaskTable,
)


class TaskRepository:
    # ------------------------------------------------------------------
    # Boards
    # ------------------------------------------------------------------

    def create_board(
        self,
        *,
        db: Session,
        project_id: str,
        name: str,
        board_type: str,
        created_by: str,
        kanban_columns: list[dict] | None = None,
    ) -> TaskBoardTable:
        from app.schemas.task import DEFAULT_KANBAN_COLUMNS

        now = datetime.now(UTC)
        max_order = db.execute(
            select(func.coalesce(func.max(TaskBoardTable.sort_order), -1))
            .where(TaskBoardTable.project_id == project_id)
        ).scalar_one()
        row = TaskBoardTable(
            id=f"tb_{uuid.uuid4().hex[:12]}",
            project_id=project_id,
            name=name,
            board_type=board_type,
            sort_order=max_order + 1,
            kanban_columns=kanban_columns if kanban_columns is not None else DEFAULT_KANBAN_COLUMNS,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def list_boards(self, *, db: Session, project_id: str) -> list[TaskBoardTable]:
        rows = db.execute(
            select(TaskBoardTable)
            .where(TaskBoardTable.project_id == project_id)
            .order_by(TaskBoardTable.is_favorite.desc(), TaskBoardTable.sort_order)
        ).scalars().all()
        return list(rows)

    def get_board(self, *, db: Session, board_id: str) -> TaskBoardTable | None:
        return db.execute(
            select(TaskBoardTable).where(TaskBoardTable.id == board_id)
        ).scalar_one_or_none()

    def update_board(
        self,
        *,
        db: Session,
        board_id: str,
        name: str | None = None,
        sort_order: int | None = None,
        is_favorite: bool | None = None,
        kanban_columns: list[dict] | None = None,
    ) -> TaskBoardTable | None:
        row = self.get_board(db=db, board_id=board_id)
        if row is None:
            return None
        if name is not None:
            row.name = name
        if sort_order is not None:
            row.sort_order = sort_order
        if is_favorite is not None:
            row.is_favorite = is_favorite
        if kanban_columns is not None:
            row.kanban_columns = kanban_columns
        row.updated_at = datetime.now(UTC)
        db.flush()
        return row

    def delete_board(self, *, db: Session, board_id: str) -> bool:
        row = self.get_board(db=db, board_id=board_id)
        if row is None:
            return False
        db.delete(row)
        db.flush()
        return True

    def count_tasks_per_board(self, *, db: Session, project_id: str) -> dict[str, int]:
        rows = db.execute(
            select(TaskTable.board_id, func.count())
            .where(TaskTable.project_id == project_id)
            .group_by(TaskTable.board_id)
        ).all()
        return {board_id: count for board_id, count in rows}

    # ------------------------------------------------------------------
    # Groups
    # ------------------------------------------------------------------

    def create_group(
        self, *, db: Session, board_id: str, name: str, sort_order: int = 0
    ) -> TaskGroupTable:
        now = datetime.now(UTC)
        row = TaskGroupTable(
            id=f"tg_{uuid.uuid4().hex[:12]}",
            board_id=board_id,
            name=name,
            sort_order=sort_order,
            created_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def get_group(self, *, db: Session, group_id: str) -> TaskGroupTable | None:
        return db.execute(
            select(TaskGroupTable).where(TaskGroupTable.id == group_id)
        ).scalar_one_or_none()

    def list_groups(self, *, db: Session, board_id: str) -> list[TaskGroupTable]:
        rows = db.execute(
            select(TaskGroupTable)
            .where(TaskGroupTable.board_id == board_id)
            .order_by(TaskGroupTable.sort_order)
        ).scalars().all()
        return list(rows)

    def update_group(
        self, *, db: Session, group_id: str, name: str | None = None, sort_order: int | None = None
    ) -> TaskGroupTable | None:
        row = self.get_group(db=db, group_id=group_id)
        if row is None:
            return None
        if name is not None:
            row.name = name
        if sort_order is not None:
            row.sort_order = sort_order
        db.flush()
        return row

    def delete_group(self, *, db: Session, group_id: str) -> bool:
        row = self.get_group(db=db, group_id=group_id)
        if row is None:
            return False
        # Ungroup tasks (SET NULL via FK ondelete, but also explicit for clarity)
        db.execute(
            select(TaskTable).where(TaskTable.group_id == group_id)
        )
        for task in db.execute(select(TaskTable).where(TaskTable.group_id == group_id)).scalars().all():
            task.group_id = None
        db.delete(row)
        db.flush()
        return True

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def create_task(
        self,
        *,
        db: Session,
        board_id: str,
        project_id: str,
        name: str,
        group_id: str | None = None,
        task_type: str = "task",
        status: str = "todo",
        assignee_id: str | None = None,
        priority: str = "medium",
        start_date=None,
        end_date=None,
        regulation: str | None = None,
        document_id: str | None = None,
        created_by: str = "",
    ) -> TaskTable:
        now = datetime.now(UTC)
        max_order = db.execute(
            select(func.coalesce(func.max(TaskTable.sort_order), -1))
            .where(TaskTable.board_id == board_id)
        ).scalar_one()
        row = TaskTable(
            id=f"tsk_{uuid.uuid4().hex[:12]}",
            board_id=board_id,
            group_id=group_id,
            project_id=project_id,
            name=name,
            task_type=task_type,
            status=status,
            assignee_id=assignee_id,
            priority=priority,
            start_date=start_date,
            end_date=end_date,
            progress=0,
            is_critical=False,
            regulation=regulation,
            document_id=document_id,
            sort_order=max_order + 1,
            created_by=created_by,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def get_task(self, *, db: Session, task_id: str) -> TaskTable | None:
        return db.execute(
            select(TaskTable).where(TaskTable.id == task_id)
        ).scalar_one_or_none()

    def list_tasks(
        self,
        *,
        db: Session,
        board_id: str,
        status: str | None = None,
        assignee_id: str | None = None,
        group_id: str | None = None,
        priority: str | None = None,
    ) -> list[TaskTable]:
        stmt = select(TaskTable).where(TaskTable.board_id == board_id)
        if status:
            stmt = stmt.where(TaskTable.status == status)
        if assignee_id:
            stmt = stmt.where(TaskTable.assignee_id == assignee_id)
        if group_id:
            stmt = stmt.where(TaskTable.group_id == group_id)
        if priority:
            stmt = stmt.where(TaskTable.priority == priority)
        stmt = stmt.order_by(TaskTable.sort_order)
        return list(db.execute(stmt).scalars().all())

    def update_task(self, *, db: Session, task_id: str, **fields) -> TaskTable | None:
        row = self.get_task(db=db, task_id=task_id)
        if row is None:
            return None
        for key, value in fields.items():
            if hasattr(row, key):
                setattr(row, key, value)
        row.updated_at = datetime.now(UTC)
        db.flush()
        return row

    def delete_task(self, *, db: Session, task_id: str) -> bool:
        row = self.get_task(db=db, task_id=task_id)
        if row is None:
            return False
        db.delete(row)
        db.flush()
        return True

    def reorder_tasks(self, *, db: Session, task_ids: list[str]) -> None:
        for i, task_id in enumerate(task_ids):
            row = self.get_task(db=db, task_id=task_id)
            if row:
                row.sort_order = i
        db.flush()

    def batch_update_tasks(
        self,
        *,
        db: Session,
        task_ids: list[str],
        status: str | None = None,
        assignee_id: str | None = None,
        priority: str | None = None,
    ) -> list[TaskTable]:
        now = datetime.now(UTC)
        updated = []
        for task_id in task_ids:
            row = self.get_task(db=db, task_id=task_id)
            if row is None:
                continue
            if status is not None:
                row.status = status
            if assignee_id is not None:
                row.assignee_id = assignee_id
            if priority is not None:
                row.priority = priority
            row.updated_at = now
            updated.append(row)
        db.flush()
        return updated

    # ------------------------------------------------------------------
    # Dependencies
    # ------------------------------------------------------------------

    def create_dependency(
        self,
        *,
        db: Session,
        source_task_id: str,
        target_task_id: str,
        dependency_type: str = "FS",
        lag_days: float = 0,
    ) -> TaskDependencyTable:
        now = datetime.now(UTC)
        row = TaskDependencyTable(
            id=f"td_{uuid.uuid4().hex[:12]}",
            source_task_id=source_task_id,
            target_task_id=target_task_id,
            dependency_type=dependency_type,
            lag_days=lag_days,
            created_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def get_dependency(self, *, db: Session, dep_id: str) -> TaskDependencyTable | None:
        return db.execute(
            select(TaskDependencyTable).where(TaskDependencyTable.id == dep_id)
        ).scalar_one_or_none()

    def list_dependencies_by_board(self, *, db: Session, board_id: str) -> list[TaskDependencyTable]:
        task_ids_subq = select(TaskTable.id).where(TaskTable.board_id == board_id).subquery()
        rows = db.execute(
            select(TaskDependencyTable).where(
                TaskDependencyTable.source_task_id.in_(select(task_ids_subq))
            )
        ).scalars().all()
        return list(rows)

    def delete_dependency(self, *, db: Session, dep_id: str) -> bool:
        row = self.get_dependency(db=db, dep_id=dep_id)
        if row is None:
            return False
        db.delete(row)
        db.flush()
        return True

    # ------------------------------------------------------------------
    # Comments
    # ------------------------------------------------------------------

    def create_comment(
        self, *, db: Session, task_id: str, user_id: str, content: str
    ) -> TaskCommentTable:
        now = datetime.now(UTC)
        row = TaskCommentTable(
            id=f"tc_{uuid.uuid4().hex[:12]}",
            task_id=task_id,
            user_id=user_id,
            content=content,
            created_at=now,
            updated_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def list_comments(self, *, db: Session, task_id: str) -> list[TaskCommentTable]:
        rows = db.execute(
            select(TaskCommentTable)
            .where(TaskCommentTable.task_id == task_id)
            .order_by(TaskCommentTable.created_at.asc())
        ).scalars().all()
        return list(rows)

    def get_comment(self, *, db: Session, comment_id: str) -> TaskCommentTable | None:
        return db.execute(
            select(TaskCommentTable).where(TaskCommentTable.id == comment_id)
        ).scalar_one_or_none()

    def delete_comment(self, *, db: Session, comment_id: str) -> bool:
        row = self.get_comment(db=db, comment_id=comment_id)
        if row is None:
            return False
        db.delete(row)
        db.flush()
        return True

    def count_comments(self, *, db: Session, task_ids: list[str]) -> dict[str, int]:
        if not task_ids:
            return {}
        rows = db.execute(
            select(TaskCommentTable.task_id, func.count())
            .where(TaskCommentTable.task_id.in_(task_ids))
            .group_by(TaskCommentTable.task_id)
        ).all()
        return {task_id: count for task_id, count in rows}

    # ------------------------------------------------------------------
    # Shares
    # ------------------------------------------------------------------

    def create_share(
        self,
        *,
        db: Session,
        board_id: str,
        share_token: str,
        permissions: str,
        expires_at: datetime | None,
        created_by: str,
    ) -> TaskBoardShareTable:
        now = datetime.now(UTC)
        row = TaskBoardShareTable(
            id=f"tbs_{uuid.uuid4().hex[:12]}",
            board_id=board_id,
            share_token=share_token,
            permissions=permissions,
            expires_at=expires_at,
            created_by=created_by,
            created_at=now,
        )
        db.add(row)
        db.flush()
        return row

    def get_share_by_token(self, *, db: Session, share_token: str) -> TaskBoardShareTable | None:
        return db.execute(
            select(TaskBoardShareTable).where(TaskBoardShareTable.share_token == share_token)
        ).scalar_one_or_none()

    # ------------------------------------------------------------------
    # Baseline
    # ------------------------------------------------------------------

    def save_baseline(self, *, db: Session, board_id: str) -> int:
        tasks = self.list_tasks(db=db, board_id=board_id)
        count = 0
        for task in tasks:
            task.baseline_planned_start = task.start_date
            task.baseline_planned_end = task.end_date
            count += 1
        db.flush()
        return count


task_repository = TaskRepository()
