from sqlalchemy.orm import Session
from sqlalchemy import select, text
from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from app.services.ai.prompt_service import ADDITION_SUMMARY_PROMPT, MODIFIED_SUMMARY_PROMPT, DELETED_SUMMARY_PROMPT, OVERALL_SUMMARY_PROMPT
from app.db.tenant_session import tenant_session_scope
from pydantic import BaseModel, Field
import asyncio
import dotenv
import logging
import numpy as np
import json

dotenv.load_dotenv()

logger = logging.getLogger(__name__)

class SummaryPoints(BaseModel):
    points: list[str] = Field(..., description="list of one line description of added/modified/deleted chunks")

class ChangeLogsSummary(BaseModel):
    summary: str = Field(..., description="brief 2-4 lines summary of changes")

_CHANGE_LOGS_MODEL = None
_SUMMARY_MODEL = None

def get_change_logs_model():
    global _CHANGE_LOGS_MODEL
    if _CHANGE_LOGS_MODEL is None:
        _CHANGE_LOGS_MODEL = init_chat_model(model="gpt-5", model_provider='openai').with_structured_output(SummaryPoints)
    return _CHANGE_LOGS_MODEL

def get_summary_model():
    global _SUMMARY_MODEL
    if _SUMMARY_MODEL is None:
        _SUMMARY_MODEL = init_chat_model(model="gpt-5", model_provider='openai').with_structured_output(ChangeLogsSummary)
    return _SUMMARY_MODEL

class DiffService:
    def __init__(self):
        pass

    def get_document(
        self, 
        document_id: str, 
        version: int,
        tenant_db_name: str
    ):
        logger.info("[DiffService] Fetching document_id=%s version=%s", document_id, version)
        with tenant_session_scope(tenant_db_name) as db:
            result = db.execute(
                    text("""
                        SELECT id, document, embedding, cmetadata
                        FROM langchain_pg_embedding
                        WHERE 
                            cmetadata->>'document_id' = :document_id
                            AND cmetadata->>'version' = :version
                    """),
                    {"document_id": document_id, "version": str(version)}
            ).all()  
        if not result:
            logger.error("[DiffService] No chunks found for document_id=%s version=%s", document_id, version)
            raise Exception("Document not found")
        logger.info("[DiffService] Fetched %d chunks for document_id=%s version=%s", len(result), document_id, version)
        return [
            {       "id": row[0],
                    "document": row[1],
                    "embedding": row[2],
                    "cmetadata": row[3]
                
            } for row in result
        ]
    
    def _to_vector(self, x):
        if isinstance(x, str):
            x = json.loads(x)
        elif hasattr(x, "tolist"):
            x = x.tolist()
        return np.array(x, dtype=float)
    
    def _cosine_similarity(self, a, b):
        a = self._to_vector(a)
        b = self._to_vector(b)
        return np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b))
    
    def _compare(self, old_docs, new_docs):
        THRESHOLD_SAME = 0.95
        THRESHOLD_MODIFIED = 0.75
        
        results = []

        used_new = set()

        for old_doc in old_docs:
            best_score = -1
            best_match = None

            for new_doc in new_docs:
                score = self._cosine_similarity(old_doc["embedding"], new_doc["embedding"])

                if score > best_score:
                    best_score = score
                    best_match = new_doc

            if best_score >= THRESHOLD_SAME:
                status = "unchanged"
                used_new.add(best_match['id'])

            elif best_score >= THRESHOLD_MODIFIED:
                status = "modified"
                used_new.add(best_match['id'])

            else:
                status = "deleted"

            results.append({
                "old_doc": old_doc,
                "new_doc": best_match,
                "score": best_score,
                "status": status
            })
        
        for new_doc in new_docs:
            if new_doc['id'] not in used_new:
                results.append({
                    "old_doc": None,
                    "new_doc": new_doc,
                    "score": None,
                    "status": "new"
                })
        
        new_added = []
        modified = []
        deleted = []
        unchanged = []

        for result in results:
            if result["status"] == "new":
                new_added.append(result['new_doc'])
            elif result["status"] == "modified":
                modified.append((result['old_doc'], result['new_doc']))
            elif result["status"] == "deleted":
                deleted.append(result['old_doc'])
            elif result["status"] == "unchanged":
                unchanged.append(result['old_doc'])
        
        return {
            "new_added": new_added,
            "modified": modified,
            "deleted": deleted,
            "unchanged": unchanged
        }

        logger.info(
            "[DiffService] Compare result: %d new, %d modified, %d deleted, %d unchanged",
            len(new_added), len(modified), len(deleted), len(unchanged)
        )
    
    def pack_chunks(self, chunks, max_chars=30000):
        batch = []
        current_size = 0

        for chunk in chunks:
            text = f"Chunk No. {len(batch)+1}\n" + chunk["document"]

            if current_size + len(text) > max_chars:
                yield batch
                batch = []
                current_size = 0

            batch.append(text)
            current_size += len(text)

        if batch:
            yield batch
    
    def pack_modified_chunks(self, chunks, max_chars=12000):
        batch = []
        current_size = 0

        for old_doc, new_doc in chunks:
            text = f"Chunk No. {len(batch)+1}\n" + "\nOld Document: " + old_doc["document"] + "\n" + "New Document: " + new_doc["document"]

            if current_size + len(text) > max_chars:
                yield batch
                batch = []
                current_size = 0

            batch.append(text)
            current_size += len(text)

        if batch:
            yield batch
    
    def summarize_additions(self, new_docs: list):
        logger.info("[DiffService] Summarising %d added chunks", len(new_docs))
        content = ''
        points = []

        for batch in self.pack_chunks(new_docs):
            content += "\n".join(batch)
            response = get_change_logs_model().invoke([
                SystemMessage(ADDITION_SUMMARY_PROMPT),
                HumanMessage(content)
            ])
            points.extend(response.points)
        
        logger.info("[DiffService] Addition summary: %d points", len(points))
        return points
    
    def summarize_modifications(self, modified_chunks: list):
        logger.info("[DiffService] Summarising %d modified chunks", len(modified_chunks))
        content = ''
        points = []

        for batch in self.pack_modified_chunks(modified_chunks):
            content += "\n".join(batch)
            response = get_change_logs_model().invoke([
                SystemMessage(MODIFIED_SUMMARY_PROMPT),
                HumanMessage(content)
            ])
            points.extend(response.points)
        
        logger.info("[DiffService] Modification summary: %d points", len(points))
        return points
    
    def summarize_deletions(self, deleted_chunks: list):
        logger.info("[DiffService] Summarising %d deleted chunks", len(deleted_chunks))
        content = ''
        points = []

        for batch in self.pack_chunks(deleted_chunks):
            content += "\n".join(batch)
            response = get_change_logs_model().invoke([
                SystemMessage(DELETED_SUMMARY_PROMPT),
                HumanMessage(content)
            ])
            points.extend(response.points)
        
        logger.info("[DiffService] Deletion summary: %d points", len(points))
        return points
        
    async def get_diff(
        self, 
        new_document_id: str, 
        prev_document_id:str,
        old_version: str, 
        new_version: str, 
        tenant_db_name: str
    ) -> dict:
        
        logger.info("[DiffService] Starting diff: prev_doc=%s v%s → new_doc=%s v%s", prev_document_id, old_version, new_document_id, new_version)
        old_docs, new_docs = await asyncio.gather(
            asyncio.to_thread(self.get_document, prev_document_id, old_version, tenant_db_name),
            asyncio.to_thread(self.get_document, new_document_id, new_version, tenant_db_name)
        )

        changes = self._compare(old_docs, new_docs)
        logger.info(
            "[DiffService] Compare result: %d new, %d modified, %d deleted, %d unchanged",
            len(changes["new_added"]), len(changes["modified"]),
            len(changes["deleted"]), len(changes["unchanged"]),
        )

        new_added, modified, deleted = await asyncio.gather(
            asyncio.to_thread(self.summarize_additions, changes["new_added"]),
            asyncio.to_thread(self.summarize_modifications, changes["modified"]),
            asyncio.to_thread(self.summarize_deletions, changes["deleted"])
        )

        logger.info("[DiffService] Diff complete for new_doc=%s", new_document_id)
        return {
            "new_changes": new_added,
            "updated_changes": modified,
            "deleted_changes": deleted
        }
    
    async def delete_old_version(self, document_id: str, version: str, tenant_db_name: str):
        logger.info("[DiffService] Deleting old version: document_id=%s version=%s", document_id, version)
        with tenant_session_scope(tenant_db_name) as db:
            embeddings_exist = db.execute(text("SELECT to_regclass('langchain_pg_embedding')")).scalar() is not None
            if embeddings_exist:
                db.execute(
                    text("""
                        DELETE FROM langchain_pg_embedding
                        WHERE cmetadata @> :metadata_filter
                    """),
                    {"metadata_filter": json.dumps({
                                        "document_id": document_id,
                                        "version": str(version)
                                    })}
                )
        logger.info("[DiffService] Deleted old version: document_id=%s version=%s", document_id, version)
    
    async def change_log_summary(self, change_logs:dict):
        logger.info("[DiffService] Generating overall change log summary")
        new_added = "\n".join(change_logs["new_changes"])
        modified = "\n".join(change_logs["updated_changes"])
        deleted = "\n".join(change_logs["deleted_changes"])

        content = f"""
        New Added: {new_added}
        Modified: {modified}
        Deleted: {deleted}
        """
        response = await get_summary_model().ainvoke([
            SystemMessage(OVERALL_SUMMARY_PROMPT),
            HumanMessage(content)
        ])

        logger.info("[DiffService] Overall change log summary generated")
        return response.summary
    
diff_service = DiffService()