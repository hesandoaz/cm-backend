from langgraph.graph import StateGraph, START, END
from typing import TypedDict, Literal
from app.services.ai.vector_service import get_vector_service
from app.services.ai.diff_service import diff_service
from app.services.ai.doc_summary import doc_summary_service
from langchain_core.documents import Document
import tempfile
import os
import asyncio
import aiofiles
import logging

logger = logging.getLogger(__name__)


class IngestionState(TypedDict):
    doc_id: str
    project_id: str
    file_name: str
    file_content: bytes
    file_path: str
    tenant_db_name: str
    version: int
    docs: list[Document]
    chunks: list[Document]
    page_count: int | None = None
    change_logs: dict | None = None
    prev_document_id: str | None = None
    doc_summary: str | None = None
    doc_keywords: list[str] | None = None
    change_logs_summary: str | None = None
    state: Literal[
        "initialized",
        "parsing",
        "chunking",
        "ingesting",
        "summarizing_document",
        "comparing_changes",
        "summarizing_changes",
        "deleting_old_version",
        "completed",
        "failed",
    ]
    error: str | None


async def initializer(state: IngestionState) -> dict:
    logger.info("[Ingestion] Starting ingestion for doc=%s version=%s", state.get("doc_id"), state.get("version"))
    return {"state": "parsing"}


async def parser(state: IngestionState) -> dict:
    logger.info("[Parser] Parsing file '%s' for doc=%s", state.get("file_name"), state.get("doc_id"))
    try:
        vector_service = get_vector_service(state["tenant_db_name"])
        with tempfile.TemporaryDirectory() as temp_dir:
            file_path = os.path.join(temp_dir, state["file_name"])

            async with aiofiles.open(file_path, "wb") as f:
                await f.write(state["file_content"])

            cnt, docs = await vector_service.aparse_by_extension(
                state["doc_id"],
                state["project_id"],
                file_path,
                state["file_name"],
                state["file_path"],
                version=state.get("version", 1),
            )

        logger.info("[Parser] Parsed %d page(s)/slide(s) for doc=%s", cnt, state.get("doc_id"))
        return {
            "docs": docs,
            "page_count": cnt,
            "state": "chunking",
        }

    except Exception as e:
        logger.error("[Parser] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }


async def chunker(state: IngestionState) -> dict:
    if state.get("state") == "failed":
        return {}

    logger.info("[Chunker] Splitting docs for doc=%s", state.get("doc_id"))
    try:
        vector_service = get_vector_service(state["tenant_db_name"])
        chunks = await vector_service.asplit_docs(state["docs"])

        logger.info("[Chunker] Created %d chunks for doc=%s", len(chunks), state.get("doc_id"))
        return {
            "chunks": chunks,
            "docs": [],
            "state": "ingesting",
        }

    except Exception as e:
        logger.error("[Chunker] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }


async def ingestor(state: IngestionState) -> dict:
    if state.get("state") == "failed":
        return {}

    logger.info("[Ingestor] Ingesting %d chunks for doc=%s", len(state.get("chunks", [])), state.get("doc_id"))
    try:
        vector_service = get_vector_service(state["tenant_db_name"])
        await vector_service.aingest_docs(state["chunks"])

        logger.info("[Ingestor] Ingestion complete for doc=%s version=%s", state.get("doc_id"), state.get("version"))
        if state["version"] > 1:
            return {
                "chunks": [],
                "state": "comparing_changes",
            }

        return {
            "chunks": [],
            "state": "summarizing_document",
        }

    except Exception as e:
        logger.error("[Ingestor] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }

async def diff_analyzer(state: IngestionState) -> dict:
    if state.get("state") == "failed":
        return {}

    logger.info("[DiffAnalyzer] Comparing versions %s→%s for doc=%s", state.get("version", 1) - 1, state.get("version"), state.get("doc_id"))
    try:
        change_logs = await diff_service.get_diff(
            state["doc_id"],
            state["prev_document_id"],
            state["version"] - 1,
            state["version"],
            state["tenant_db_name"]
        )

        logger.info(
            "[DiffAnalyzer] Diff complete for doc=%s: %d added, %d modified, %d deleted",
            state.get("doc_id"),
            len(change_logs.get("new_changes", [])),
            len(change_logs.get("updated_changes", [])),
            len(change_logs.get("deleted_changes", [])),
        )
        return {
            "state": "summarizing_changes",
            "change_logs": change_logs
        }

    except Exception as e:
        logger.error("[DiffAnalyzer] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }

async def change_log_summarizer(state: IngestionState) -> dict:
    if state.get("state") == "failed":
        return {}

    logger.info("[ChangeLogSummarizer] Summarising change logs for doc=%s", state.get("doc_id"))
    try:
        change_logs_summary = await diff_service.change_log_summary(state["change_logs"])

        logger.info("[ChangeLogSummarizer] Summary generated for doc=%s", state.get("doc_id"))
        return {
            "state": "deleting_old_version",
            "change_logs_summary": change_logs_summary
        }

    except Exception as e:
        logger.error("[ChangeLogSummarizer] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }

async def delete_previous_version(state: IngestionState) -> dict:
    if state.get("state") == "failed":
        return {}

    logger.info("[DeletePrevVersion] Deleting version=%s for prev_doc=%s", state.get("version", 1) - 1, state.get("prev_document_id"))
    try:
        await diff_service.delete_old_version(
            state["prev_document_id"],
            state["version"] - 1,
            state["tenant_db_name"]
        )
        logger.info("[DeletePrevVersion] Deleted old version for doc=%s", state.get("doc_id"))
        return {
            "state": "summarizing_document",
        }

    except Exception as e:
        logger.error("[DeletePrevVersion] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "failed",
            "error": str(e),
        }


async def doc_summarizer(state: IngestionState) -> dict:

    if state.get("state") == "failed":
        return {}

    logger.info("[DocSummarizer] Generating summary for doc=%s version=%s", state.get("doc_id"), state.get("version"))
    try:
        result = await doc_summary_service.generate_summary(
            document_id=state["doc_id"],
            tenant_db_name=state["tenant_db_name"],
            version=state.get("version"),
        )

        logger.info(
            "[DocSummarizer] Summary generated (%d chars) with %d keywords for doc=%s",
            len(result["summary"]),
            len(result["keywords"]),
            state["doc_id"],
        )

        return {
            "state": "completed",
            "doc_summary": result["summary"],
            "doc_keywords": result["keywords"],
        }

    except Exception as e:
        logger.error("[DocSummarizer] Failed for doc=%s: %s", state.get("doc_id"), str(e), exc_info=True)
        return {
            "state": "completed",
            "doc_summary": None,
            "doc_keywords": [],
        }


async def condition(state: IngestionState) -> Literal["diff_analyzer", "doc_summarizer"]:
    if state["version"] > 1:
        return "diff_analyzer"

    return "doc_summarizer"

def create_ingestion_workflow():
    workflow = StateGraph(IngestionState)

    workflow.add_node("initializer", initializer)
    workflow.add_node("parser", parser)
    workflow.add_node("chunker", chunker)
    workflow.add_node("ingestor", ingestor)
    workflow.add_node("diff_analyzer", diff_analyzer)
    workflow.add_node("change_log_summarizer", change_log_summarizer)
    workflow.add_node("delete_previous_version", delete_previous_version)
    workflow.add_node("doc_summarizer", doc_summarizer)

    workflow.add_edge(START, "initializer")
    workflow.add_edge("initializer", "parser")
    workflow.add_edge("parser", "chunker")
    workflow.add_edge("chunker", "ingestor")
    workflow.add_conditional_edges(
        "ingestor",
        condition,
        ["diff_analyzer", "doc_summarizer"]
    )
    workflow.add_edge("diff_analyzer", "change_log_summarizer")
    workflow.add_edge("change_log_summarizer", "delete_previous_version")
    workflow.add_edge("delete_previous_version", "doc_summarizer")
    workflow.add_edge("doc_summarizer", END)

    return workflow.compile()


ingest_workflow = create_ingestion_workflow()
