from langchain.chat_models import init_chat_model
from langchain_core.messages import HumanMessage, SystemMessage
from app.db.tenant_session import tenant_session_scope
from app.services.ai.prompt_service import (
    DOCUMENT_SUMMARY_MAP_PROMPT,
    DOCUMENT_SUMMARY_REDUCE_PROMPT,
    DOCUMENT_KEYWORDS_PROMPT,
)
from pydantic import BaseModel, Field
from sqlalchemy import text
import asyncio
import logging
import dotenv

dotenv.load_dotenv()

logger = logging.getLogger(__name__)


class ChunkSummary(BaseModel):
    summary: str = Field(..., description="A concise summary of the provided chunks")


class DocumentSummaryResult(BaseModel):
    summary: str = Field(..., description="A comprehensive summary of the entire document, strictly limited to 3-4 lines")


class DocumentKeywords(BaseModel):
    keywords: list[str] = Field(
        ...,
        min_length=3,
        max_length=4,
        description="3-4 concise search keywords for the document",
    )



_MAP_MODEL_INSTANCE = None
_REDUCE_MODEL_INSTANCE = None
_KEYWORD_MODEL_INSTANCE = None

def get_map_model():
    global _MAP_MODEL_INSTANCE
    if _MAP_MODEL_INSTANCE is None:
        _MAP_MODEL_INSTANCE = init_chat_model(model="gpt-5-mini", model_provider="openai").with_structured_output(ChunkSummary)
    return _MAP_MODEL_INSTANCE

def get_reduce_model():
    global _REDUCE_MODEL_INSTANCE
    if _REDUCE_MODEL_INSTANCE is None:
        _REDUCE_MODEL_INSTANCE = init_chat_model(model="gpt-5", model_provider="openai").with_structured_output(DocumentSummaryResult)
    return _REDUCE_MODEL_INSTANCE

def get_keyword_model():
    global _KEYWORD_MODEL_INSTANCE
    if _KEYWORD_MODEL_INSTANCE is None:
        _KEYWORD_MODEL_INSTANCE = init_chat_model(model="gpt-5-mini", model_provider="openai").with_structured_output(DocumentKeywords)
    return _KEYWORD_MODEL_INSTANCE


class DocSummaryService:

    def _fetch_chunks(
        self,
        document_id: str,
        tenant_db_name: str,
        version: int | None = None,
    ) -> list[dict]:

        with tenant_session_scope(tenant_db_name) as db:
            params: dict = {"document_id": document_id}
            version_clause = ""
            if version is not None:
                version_clause = "AND cmetadata->>'version' = :version"
                params["version"] = str(version)

            rows = db.execute(
                text(f"""
                    SELECT id, document, cmetadata
                    FROM langchain_pg_embedding
                    WHERE cmetadata->>'document_id' = :document_id
                    {version_clause}
                    ORDER BY (cmetadata->>'chunk_index')::int ASC
                """),
                params,
            ).all()

        if not rows:
            raise ValueError(
                f"No chunks found for document_id={document_id}"
                + (f" version={version}" if version is not None else "")
            )

        return [
            {"id": row[0], "document": row[1], "cmetadata": row[2]}
            for row in rows
        ]


    @staticmethod
    def _pack_chunks(chunks: list[dict], max_chars: int = 30000) -> list[str]:

        batches: list[str] = []
        current_parts: list[str] = []
        current_size = 0

        for i, chunk in enumerate(chunks):
            piece = f"[Chunk {i + 1}]\n{chunk['document']}\n"
            piece_len = len(piece)

            if current_size + piece_len > max_chars and current_parts:
                batches.append("\n".join(current_parts))
                current_parts = []
                current_size = 0

            current_parts.append(piece)
            current_size += piece_len

        if current_parts:
            batches.append("\n".join(current_parts))

        return batches


    async def _map_summarise(self, batch_text: str) -> str:
        """Summarise a single batch of chunks."""
        response = await get_map_model().ainvoke([
            SystemMessage(content=DOCUMENT_SUMMARY_MAP_PROMPT),
            HumanMessage(content=batch_text),
        ])
        return response.summary


    async def _reduce_summaries(self, partial_summaries: list[str]) -> str:

        combined = "\n\n---\n\n".join(
            f"[Section {i + 1} Summary]\n{s}" for i, s in enumerate(partial_summaries)
        )

        if len(combined) <= 30_000:
            response = await get_reduce_model().ainvoke([
                SystemMessage(content=DOCUMENT_SUMMARY_REDUCE_PROMPT),
                HumanMessage(content=combined),
            ])
            return response.summary

        mid = len(partial_summaries) // 2
        left_summary, right_summary = await asyncio.gather(
            self._reduce_summaries(partial_summaries[:mid]),
            self._reduce_summaries(partial_summaries[mid:]),
        )
        return await self._reduce_summaries([left_summary, right_summary])

    async def _extract_keywords(self, summary: str) -> list[str]:
        """Derive 3-4 concise search keywords from the final summary."""
        response = await get_keyword_model().ainvoke([
            SystemMessage(content=DOCUMENT_KEYWORDS_PROMPT),
            HumanMessage(content=summary),
        ])
        return response.keywords

    async def generate_summary(
        self,
        document_id: str,
        tenant_db_name: str,
        version: int | None = None,
    ) -> dict:
        
        chunks = await asyncio.to_thread(
            self._fetch_chunks, document_id, tenant_db_name, version
        )
        chunk_count = len(chunks)
        logger.info("DocSummary: fetched %d chunks for document %s", chunk_count, document_id)

        batches = self._pack_chunks(chunks)
        logger.info("DocSummary: created %d map batches", len(batches))

        semaphore = asyncio.Semaphore(5)

        async def _bounded_map(batch: str) -> str:
            async with semaphore:
                return await self._map_summarise(batch)

        partial_summaries = await asyncio.gather(
            *[_bounded_map(b) for b in batches]
        )

        if len(partial_summaries) == 1:
            final_summary = partial_summaries[0]
        else:
            final_summary = await self._reduce_summaries(list(partial_summaries))

        logger.info("DocSummary: generated final summary (%d chars)", len(final_summary))

        keywords = await self._extract_keywords(final_summary)
        logger.info("DocSummary: extracted keywords %s", keywords)

        return {
            "summary": final_summary,
            "keywords": keywords,
            "chunk_count": chunk_count,
        }


doc_summary_service = DocSummaryService()
