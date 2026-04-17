from langgraph.graph import StateGraph, END, START
from typing import TypedDict, Annotated, Literal, Dict, List
from pydantic import BaseModel, Field
import operator
from langgraph.types import Send
from langchain_core.documents import Document
from langchain_core.messages import SystemMessage, HumanMessage
from langchain.chat_models import init_chat_model
from sqlalchemy import text
from app.db.tenant_session import tenant_session_scope
from langgraph.config import RunnableConfig
from app.services.ai.vector_service import _get_regulation_vector_service
from app.services.ai.prompt_service import (
    COMPLIANCE_CLASSIFIER_PROMPT,
    COMPLIANCE_SUGGESTION_PROMPT,
    COMPLIANCE_SUMMARY_PROMPT,
    COMPLIANCE_REPORT_PROMPT,
)

import asyncio
import logging

logger = logging.getLogger(__name__)

class ComplianceItem(BaseModel):
    regulation_text: str = Field(..., description="The regulation excerpt being checked against")
    status: Literal["compliant", "non_compliant", "partially_compliant"] = Field(
        ..., description="Compliance status"
    )
    explanation: str = Field(
        ..., description="1-3 sentence explanation of why this status was assigned"
    )


class ClassifyResult(BaseModel):

    relevant: bool = Field(
        ..., description="Whether the chunk is relevant to any of the provided regulations"
    )
    items: List[ComplianceItem] = Field(
        default_factory=list,
        description="List of compliance items — empty if the chunk is not relevant",
    )


class SuggestionItem(BaseModel):
    """A single remediation suggestion."""
    regulation: str = Field(..., description="The regulation text")
    status: Literal["non_compliant", "partially_compliant"] = Field(
        ..., description="Compliance status"
    )
    issue: str = Field(..., description="Brief 1-line summary of the problem")
    suggestion: str = Field(
        ..., description="Detailed actionable recommendation to achieve compliance"
    )
    priority: Literal["high", "medium", "low"] = Field(
        ..., description="Priority level of the remediation"
    )


class SuggestionResult(BaseModel):
    suggestions: List[SuggestionItem] = Field(
        default_factory=list, description="List of remediation suggestion items"
    )


class ComplianceSummaryResult(BaseModel):
    summary: str = Field(..., description="Plain-language summary of what needs to change")


class ComplianceReportResult(BaseModel):
    report: str = Field(..., description="Full compliance report in markdown format")


_CLASSIFIER_MODEL = None
_SUGGESTION_MODEL = None
_SUMMARY_MODEL = None
_REPORT_MODEL = None

def get_classifier_model():
    global _CLASSIFIER_MODEL
    if _CLASSIFIER_MODEL is None:
        _CLASSIFIER_MODEL = init_chat_model(
            model="gpt-5-mini", model_provider="openai"
        ).with_structured_output(ClassifyResult)
    return _CLASSIFIER_MODEL

def get_suggestion_model():
    global _SUGGESTION_MODEL
    if _SUGGESTION_MODEL is None:
        _SUGGESTION_MODEL = init_chat_model(
            model="gpt-5", model_provider="openai"
        ).with_structured_output(SuggestionResult)
    return _SUGGESTION_MODEL

def get_summary_model():
    global _SUMMARY_MODEL
    if _SUMMARY_MODEL is None:
        _SUMMARY_MODEL = init_chat_model(
            model="gpt-5", model_provider="openai"
        ).with_structured_output(ComplianceSummaryResult)
    return _SUMMARY_MODEL

def get_report_model():
    global _REPORT_MODEL
    if _REPORT_MODEL is None:
        _REPORT_MODEL = init_chat_model(
            model="claude-sonnet-4-6", model_provider="anthropic"
        )
    return _REPORT_MODEL


class ComplianceState(TypedDict):
    document_id: str
    chunk_text: str 
    chunk_texts: List[str]
    compliance_items: Annotated[List[dict], operator.add]
    sources: Annotated[list[dict], operator.add]

    suggestions: List[dict]   
    summary: str              
    report: str               

async def fetch_document(state: ComplianceState, config:RunnableConfig):
    tenant_db_name = config["configurable"]["tenant_db_name"]
    document_id = state["document_id"]

    logger.info("[Compliance] Fetching chunks for document_id=%s", document_id)

    def _fetch_sync():
        with tenant_session_scope(tenant_db_name) as db:
            return db.execute(
                text("""
                    SELECT e.id, e.document, e.cmetadata
                    FROM langchain_pg_embedding e
                    JOIN langchain_pg_collection c
                    ON e.collection_id = c.uuid
                    WHERE c.name = :collection_name
                    AND e.cmetadata->>'document_id' = :document_id
                    ORDER BY (e.cmetadata->>'chunk_index')::int ASC
                    """),
                    {"document_id": document_id, "collection_name": "documents"},
                    ).all()

    result = await asyncio.to_thread(_fetch_sync)

    if not result:
        raise ValueError(f"No chunks found for document_id={document_id}")

    logger.info("[Compliance] Found %d chunks — fanning out classify_chunk", len(result))

    # Store chunks in state for the routing function
    return {"chunk_texts": [row.document for row in result]}


def route_chunks(state: ComplianceState):
    """Conditional edge function: returns Send objects to fan out classify_chunk."""
    document_id = state["document_id"]
    return [
        Send(
            "classify_chunk",
            {
                "document_id": document_id,
                "chunk_text": chunk_text,
                "compliance_items": [],
                "suggestions": [],
                "summary": "",
                "report": "",
            },
        )
        for chunk_text in state["chunk_texts"]
    ]


async def classify_chunk(state: ComplianceState):

    chunk_text = state["chunk_text"]
    logger.info("[Compliance] Classifying chunk (len=%d chars)", len(chunk_text))
    regulations = await _get_regulation_vector_service().asearch_regulations(chunk_text)
    
    if not regulations:
        logger.info("[Compliance] No regulations found for chunk — skipping")
        return {"compliance_items": []}

    reg_text = "\n\n".join(
        f"[Regulation {i + 1}]\nlaw_name:{reg.metadata['law_name']}\ncontent:{reg.page_content}"
        for i, reg in enumerate(regulations)
    )
    
    content = f"""## Document Chunk
                {chunk_text}

                ## Regulations
                {reg_text}"""

    result: ClassifyResult = await get_classifier_model().ainvoke([
        SystemMessage(content=COMPLIANCE_CLASSIFIER_PROMPT),
        HumanMessage(content=content),
    ])

    if not result.relevant or not result.items:
        logger.info("[Compliance] Chunk not relevant to any regulation")
        return {"compliance_items": [], "sources": []}

    items = []
    for item in result.items:
        items.append({
            "chunk_text": chunk_text,
            "regulation_text": item.regulation_text,
            "status": item.status,
            "explanation": item.explanation
        })

    logger.info(
        "[Compliance] Classified chunk: %d compliant, %d non-compliant, %d partial",
        sum(1 for i in items if i["status"] == "compliant"),
        sum(1 for i in items if i["status"] == "non_compliant"),
        sum(1 for i in items if i["status"] == "partially_compliant"),
    )

    return {"compliance_items": items, "sources": [{reg.metadata['law_name']:reg.metadata['source']} for reg in regulations]}

async def collect_results(state: ComplianceState):
    return {}

async def generate_suggestions(state: ComplianceState):
    all_items = state["compliance_items"]

    non_compliant = [i for i in all_items if i["status"] == "non_compliant"]
    partial = [i for i in all_items if i["status"] == "partially_compliant"]
    actionable = non_compliant + partial

    logger.info(
        "[Compliance] Generating suggestions for %d actionable items "
        "(%d non-compliant, %d partial)",
        len(actionable), len(non_compliant), len(partial),
    )

    if not actionable:
        logger.info("[Compliance] No actionable items — document is fully compliant")
        return {
            "suggestions": [],
            "summary": "The document is fully compliant with all applicable regulations. No changes are required.",
        }

    findings_text = ""
    for i, item in enumerate(actionable):
        findings_text += f"""
                        --- Finding {i + 1} ---
                        Regulation: {item['regulation_text']}
                        Status: {item['status']}
                        Explanation: {item['explanation']}
                        """

    suggestion_result: SuggestionResult = await get_suggestion_model().ainvoke([
        SystemMessage(content=COMPLIANCE_SUGGESTION_PROMPT),
        HumanMessage(content=findings_text),
    ])

    suggestion_dicts = [s.model_dump() for s in suggestion_result.suggestions]

    summary_input = f"""## Compliance Items
                    {findings_text}

                    ## Suggestions
                    """
    for s in suggestion_result.suggestions:
        summary_input += f"- [{s.priority.upper()}] {s.issue}: {s.suggestion}\n"

    # Run summary LLM in parallel with nothing (already after suggestions), but
    # isolate it so future sibling tasks can be added without sequencing concerns.
    summary_result: ComplianceSummaryResult = await get_summary_model().ainvoke([
        SystemMessage(content=COMPLIANCE_SUMMARY_PROMPT),
        HumanMessage(content=summary_input),
    ])

    logger.info("[Compliance] Generated %d suggestions and summary", len(suggestion_dicts))

    return {
        "suggestions": suggestion_dicts,
        "summary": summary_result.summary,
    }


async def generate_report(state: ComplianceState, config: RunnableConfig):
    all_items = state["compliance_items"]
    suggestions = state["suggestions"]
    summary = state["summary"]

    compliant = [i for i in all_items if i["status"] == "compliant"]
    non_compliant = [i for i in all_items if i["status"] == "non_compliant"]
    partial = [i for i in all_items if i["status"] == "partially_compliant"]

    total = len(all_items)
    score = round((len(compliant) / total) * 100, 1) if total > 0 else 0

    logger.info(
        "[Compliance] Generating report — %d total items, score=%.1f%%",
        total, score,
    )

    suggestion_map: Dict[str, dict] = {}
    for s in suggestions:
        suggestion_map[s["regulation"]] = s

    report_input = f"""## Statistics
                    - Total items checked: {total}
                    - Compliant: {len(compliant)}
                    - Non-compliant: {len(non_compliant)}
                    - Partially compliant: {len(partial)}
                    - Compliance score: {score}%

                    ## Plain-Language Summary
                    {summary}

                    ## Compliant Items
                    """
    for item in compliant:
        report_input += f"- Regulation: {item['regulation_text']}\n  Explanation: {item['explanation']}\n\n"

    report_input += "\n## Non-Compliant Items\n"
    for item in non_compliant:
        s = suggestion_map.get(item["regulation_text"], {})
        report_input += f"""- Regulation: {item['regulation_text']}
                        Explanation: {item['explanation']}
                        Issue: {s.get('issue', 'N/A')}
                        Suggestion: {s.get('suggestion', 'N/A')}
                        Priority: {s.get('priority', 'N/A')}

                        """

    report_input += "\n## Partially Compliant Items\n"
    for item in partial:
        s = suggestion_map.get(item["regulation_text"], {})
        report_input += f"""- Regulation: {item['regulation_text']}
                        Explanation: {item['explanation']}
                        Issue: {s.get('issue', 'N/A')}
                        Suggestion: {s.get('suggestion', 'N/A')}
                        Priority: {s.get('priority', 'N/A')}

                        """

    report_result = await get_report_model().ainvoke([
        SystemMessage(content=COMPLIANCE_REPORT_PROMPT),
        HumanMessage(content=report_input),
    ])

    logger.info("[Compliance] Report generated (%d chars)", len(report_result.content))

    return {
        "report": report_result.content,
    }

def build_compliance_graph():
    """Build and compile the compliance-checking LangGraph."""
    workflow = StateGraph(ComplianceState)

    workflow.add_node("fetch_document", fetch_document)
    workflow.add_node("classify_chunk", classify_chunk)
    workflow.add_node("collect_results", collect_results)
    workflow.add_node("generate_suggestions", generate_suggestions)
    workflow.add_node("generate_report", generate_report)

    workflow.add_edge(START, "fetch_document")
    workflow.add_conditional_edges("fetch_document", route_chunks, ["classify_chunk"])
    workflow.add_edge("classify_chunk", "collect_results")   
    workflow.add_edge("collect_results", "generate_suggestions")
    workflow.add_edge("generate_suggestions", "generate_report")
    workflow.add_edge("generate_report", END)

    return workflow.compile()


compliance_workflow = build_compliance_graph()
