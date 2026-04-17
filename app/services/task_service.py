"""Task service — WBS auto-generation and Critical Path Method (CPM) calculation."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.db.tenant_models import TaskDependencyTable, TaskTable
from app.repositories.task_repository import task_repository


class TaskService:
    # ------------------------------------------------------------------
    # WBS auto-generation
    # ------------------------------------------------------------------

    def regenerate_wbs(self, *, db: Session, board_id: str) -> None:
        """Regenerate WBS codes for all tasks in a board based on group and sort order."""
        groups = task_repository.list_groups(db=db, board_id=board_id)
        tasks = task_repository.list_tasks(db=db, board_id=board_id)

        group_order: dict[str | None, int] = {}
        for i, g in enumerate(groups, start=1):
            group_order[g.id] = i
        # Ungrouped tasks go last
        next_group_idx = len(groups) + 1

        # Group tasks by group_id, preserving sort_order
        grouped: dict[str | None, list[TaskTable]] = defaultdict(list)
        for t in tasks:
            grouped[t.group_id].append(t)

        db.execute(update(TaskTable).where(TaskTable.board_id == board_id).values(wbs=None))
        db.flush()

        milestone_counter = 0
        for gid in [g.id for g in groups] + [None]:
            group_tasks = grouped.get(gid, [])
            g_idx = group_order.get(gid, next_group_idx)
            task_counter = 0
            for t in group_tasks:
                if t.task_type == "milestone":
                    milestone_counter += 1
                    t.wbs = f"M{milestone_counter}"
                else:
                    task_counter += 1
                    t.wbs = f"{g_idx}.{task_counter}"
        db.flush()

    # ------------------------------------------------------------------
    # Critical Path Method (CPM)
    # ------------------------------------------------------------------

    def calculate_critical_path(self, *, db: Session, board_id: str) -> list[str]:
        """
        Run forward/backward pass CPM on all tasks in a board.
        Updates is_critical and slack_days on each task row.
        Returns list of critical task IDs.
        """
        tasks = task_repository.list_tasks(db=db, board_id=board_id)
        deps = task_repository.list_dependencies_by_board(db=db, board_id=board_id)

        if not tasks:
            return []

        task_map: dict[str, TaskTable] = {t.id: t for t in tasks}

        # Duration in days for each task
        def _duration(t: TaskTable) -> float:
            if t.start_date and t.end_date:
                d = (t.end_date - t.start_date).days
                return max(d, 0)
            return 0

        durations: dict[str, float] = {t.id: _duration(t) for t in tasks}

        # Build adjacency lists
        successors: dict[str, list[TaskDependencyTable]] = defaultdict(list)
        predecessors: dict[str, list[TaskDependencyTable]] = defaultdict(list)
        for dep in deps:
            if dep.source_task_id in task_map and dep.target_task_id in task_map:
                successors[dep.source_task_id].append(dep)
                predecessors[dep.target_task_id].append(dep)

        task_ids = list(task_map.keys())

        # -- Forward pass: earliest start (ES) and earliest finish (EF) --
        es: dict[str, float] = {}
        ef: dict[str, float] = {}

        # Topological sort via Kahn's algorithm
        in_degree: dict[str, int] = {tid: 0 for tid in task_ids}
        for dep in deps:
            if dep.target_task_id in in_degree and dep.source_task_id in task_map:
                in_degree[dep.target_task_id] += 1

        queue = [tid for tid in task_ids if in_degree[tid] == 0]
        topo_order: list[str] = []
        for tid in task_ids:
            es[tid] = 0.0

        while queue:
            tid = queue.pop(0)
            topo_order.append(tid)
            for dep in successors.get(tid, []):
                target = dep.target_task_id
                if target not in in_degree:
                    continue
                # ES[target] = max(ES[target], EF[source] + lag)
                candidate = es.get(tid, 0) + durations[tid] + dep.lag_days
                es[target] = max(es.get(target, 0), candidate)
                in_degree[target] -= 1
                if in_degree[target] == 0:
                    queue.append(target)

        # EF = ES + duration
        for tid in task_ids:
            ef[tid] = es.get(tid, 0) + durations[tid]

        # Project duration
        project_end = max(ef.values()) if ef else 0

        # -- Backward pass: latest finish (LF) and latest start (LS) --
        lf: dict[str, float] = {tid: project_end for tid in task_ids}
        ls: dict[str, float] = {}

        for tid in reversed(topo_order):
            for dep in successors.get(tid, []):
                target = dep.target_task_id
                if target in ls:
                    candidate = ls[target] - dep.lag_days
                    lf[tid] = min(lf[tid], candidate)
            ls[tid] = lf[tid] - durations[tid]

        # -- Calculate slack and mark critical --
        critical_ids: list[str] = []
        for tid in task_ids:
            slack = ls.get(tid, 0) - es.get(tid, 0)
            task = task_map[tid]
            task.slack_days = round(slack, 2)
            task.is_critical = abs(slack) < 0.001
            if task.is_critical:
                critical_ids.append(tid)

        db.flush()
        return critical_ids


task_service = TaskService()
