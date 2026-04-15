from uuid import UUID
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, insert, and_, delete, update
from sqlalchemy.orm import Session

from app.db.tenant_models import ChatTable

class ChatRepository:
    
    def delete_thread(
        self, 
        thread_id: UUID, 
        db: Session
    ):
        db.execute(
            delete(ChatTable)
            .where(ChatTable.thread_id == thread_id)
        )
        db.commit()
        return
    
    def create_thread(
        self, 
        thread_id: UUID, 
        user_id: str, 
        db: Session,
        title: str = "New Chat",
        project_id: str | None = None, 
        document_id: str | None = None, 
    ):
        db.execute(
            insert(ChatTable)
            .values(
                thread_id=thread_id,
                user_id=user_id,
                title=title,
                project_id=project_id,
                document_id=document_id,
            )
        )
        db.commit()
        return
    
    def get_by_thread_id(
        self, 
        thread_id: UUID, 
        db: Session
    ):
        return db.execute(
            select(ChatTable)
            .where(ChatTable.thread_id == thread_id)
        ).scalar_one_or_none()
    
    def get_by_project_id(
        self, 
        project_id: str, 
        db: Session
    ):
        return db.execute(
            select(ChatTable)
            .where(ChatTable.project_id == project_id)
        ).scalar_one_or_none()
    
    def get_by_document_id(
        self, 
        document_id: str, 
        db: Session
    ):
        return db.execute(
            select(ChatTable)
            .where(ChatTable.document_id == document_id)
        ).scalar_one_or_none()
    
    def get_main_thread_list_by_user_id(
        self, 
        user_id: str, 
        db: Session
    ):
        return db.execute(
            select(ChatTable.thread_id)
            .where(and_(ChatTable.user_id == user_id, ChatTable.project_id.is_(None), ChatTable.document_id.is_(None)))
        ).scalars().all()
    
    def get_project_thread_list_by_user_id(
        self,
        user_id: str,
        project_id: str,
        db: Session
    ):
        return db.execute(
            select(ChatTable.thread_id)
            .where(and_(ChatTable.user_id == user_id, ChatTable.project_id == project_id))
        ).scalars().all()

    def get_project_threads_with_metadata(
        self,
        user_id: str,
        project_id: str,
        db: Session,
    ) -> list[ChatTable]:
        return list(
            db.execute(
                select(ChatTable)
                .where(and_(ChatTable.user_id == user_id, ChatTable.project_id == project_id))
                .order_by(ChatTable.updated_at.desc())
            ).scalars().all()
        )

    def update_title(self, thread_id: UUID, title: str, db: Session):
        db.execute(
            update(ChatTable)
            .where(ChatTable.thread_id == thread_id)
            .values(title=title, updated_at=datetime.now(UTC))
        )
        db.commit()
    
    def get_document_thread_list_by_user_id(
        self, 
        user_id: str, 
        document_id: str,
        db: Session
    ):
        return db.execute(
            select(ChatTable.thread_id)
            .where(and_(ChatTable.user_id == user_id, ChatTable.document_id == document_id))
        ).scalars().all()
    
    def get_all_projects_thread_list_by_user_id(
        self, 
        user_id: str, 
        db: Session
    ):
        result = db.execute(
            select(ChatTable.thread_id, ChatTable.project_id)
            .where(and_(ChatTable.user_id == user_id, ChatTable.project_id.isnot(None)))
        ).all()
        return [
            {"thread_id": row.thread_id, "project_id": row.project_id}
            for row in result
        ]
    
    def get_all_documents_thread_list_by_user_id(
        self, 
        user_id: str, 
        db: Session
    ):
        result =  db.execute(
            select(ChatTable.thread_id, ChatTable.document_id)
            .where(and_(ChatTable.user_id == user_id, ChatTable.document_id.isnot(None)))
        ).all()
        return [
            {"thread_id": row.thread_id, "document_id": row.document_id}
            for row in result
        ]

    def count_by_user(self, *, db: Session, user_id: str) -> int:
        return db.execute(
            select(func.count()).select_from(ChatTable).where(ChatTable.user_id == user_id)
        ).scalar_one()

    def list_recent_by_user(self, *, db: Session, user_id: str, limit: int = 5) -> list[ChatTable]:
        rows = db.execute(
            select(ChatTable)
            .where(ChatTable.user_id == user_id)
            .order_by(ChatTable.created_at.desc())
            .limit(limit)
        ).scalars().all()
        return list(rows)


chat_repository = ChatRepository()

    
