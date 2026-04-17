from langgraph.graph import StateGraph, START, END
from langchain_core.messages import SystemMessage
from langgraph.graph.message import add_messages
from typing import Annotated, TypedDict
from langchain_core.messages import BaseMessage, SystemMessage, ToolMessage, AIMessage, HumanMessage
from langchain_core.tools import tool
from langchain_core.messages.utils import trim_messages, count_tokens_approximately
from langchain_core.runnables import RunnableConfig
from app.services.ai.prompt_service import MAIN_CHAT_SYSTEM_PROMPT, DOCUMENT_CHAT_SYSTEM_PROMPT, FOLLOW_UP_QUESTIONS_PROMPT
from typing import Literal
from pydantic import BaseModel
import dotenv
from functools import lru_cache
import operator
from langchain.chat_models import init_chat_model

from app.services.ai.vector_service import get_vector_service, invalidate_vector_service
from app.services.ai.checkpointer_service import TenantSaver

import psycopg

dotenv.load_dotenv()

MODEL_PROVIDER = {
    "gpt-5": "openai",
    "gpt-5-mini": "openai",
    "gemini-2.5-flash": "google-genai",
    "gemini-2.5-pro": "google-genai",
    "claude-sonnet-4-6": "anthropic",
}

class State(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]
    sources: Annotated[list[dict], operator.add]
    require_chat_title: Annotated[bool, "Whether the chat title is required"]
    chat_title: Annotated[str | None, "Appropriate tile based on recent chat"] = None
    follow_up_questions: Annotated[list[str] | None, "Follow-up questions"] = None

class Title(BaseModel):
    title: Annotated[str, "Appropriate tile based Questions"]

class FollowUpQuestions(BaseModel):
    questions: Annotated[list[str], "List of follow-up questions"]

@tool
async def retrieve_context(query: str, config: RunnableConfig) -> tuple[str, list]:
    """
    Retrieve relevant context from the vector store for a given query.

    This function acts as a unified knowledge retrieval layer across all scopes,
    including document-level, project-level, and tenant-wide data. It dynamically
    selects the appropriate vector store based on the tenant configuration and
    optionally applies metadata-based filtering.

    Args:
        query (str): The user query or search input.
        
    Returns:
        tuple[str, list]:
            - content (str): Aggregated textual context from retrieved documents.
            - sources (list): List of unique document IDs contributing to the context.

    Notes:
        - Can be used for any knowledge retrieval use case     
    """
    tenant_db_name = config["configurable"]["tenant_db_name"]
    filter_dict = config["configurable"].get("filter", None)

    for attempt in range(2):
        vector_service = get_vector_service(tenant_db_name)
        try:
            if filter_dict:
                docs = await vector_service.asearch(query, filter=filter_dict)
            else:
                docs = await vector_service.asearch(query)
            break
        except psycopg.OperationalError:
            if attempt == 0:
                invalidate_vector_service(tenant_db_name)
                continue
            raise
    
    content, sources = "", dict()
    for doc in docs:
        content += f"\n\n content:{doc.page_content} \n\n source: {doc.metadata.get("file_name")}"
        sources[doc.metadata.get("document_id")] = {"path": doc.metadata.get("path"), "file_name": doc.metadata.get("file_name"), "project_id": doc.metadata.get("project_id")}
    return content, sources

_CHAT_MODEL_INSTANCE = None
_TITLE_MODEL_INSTANCE = None
_FOLLOWUP_MODEL_INSTANCE = None

def get_chat_model():
    global _CHAT_MODEL_INSTANCE
    if _CHAT_MODEL_INSTANCE is None:
        _CHAT_MODEL_INSTANCE = init_chat_model(temperature=0).bind_tools([retrieve_context])
    return _CHAT_MODEL_INSTANCE

def get_title_model():
    global _TITLE_MODEL_INSTANCE
    if _TITLE_MODEL_INSTANCE is None:
        _TITLE_MODEL_INSTANCE = init_chat_model(model="gpt-5-mini", temperature=0).with_structured_output(Title)
    return _TITLE_MODEL_INSTANCE

def get_followup_model():
    global _FOLLOWUP_MODEL_INSTANCE
    if _FOLLOWUP_MODEL_INSTANCE is None:
        _FOLLOWUP_MODEL_INSTANCE = init_chat_model(model="gpt-5-mini", temperature=0).with_structured_output(FollowUpQuestions)
    return _FOLLOWUP_MODEL_INSTANCE

async def title_node(state: State) -> dict:
    if state["require_chat_title"]:
        title_system_prompt = "Generate a short, descriptive title (max 8 words) that summarizes the user's question. Return ONLY the title text, nothing else. Do not include phrases like 'Title:' or 'Chat about'. Examples: 'Concrete Design Strength Standards', 'Safety Inspection Procedures', 'Subcontract Payment Requirements'."
        messages = trim_messages(
            state['messages'],
            strategy="last",
            token_counter=count_tokens_approximately,
            max_tokens=500,
            start_on="human",
            end_on = ("human", "tool")
        )
        response = await get_title_model().ainvoke([SystemMessage(content=title_system_prompt), *messages])
        return {"chat_title": response.title}
    return {}

async def chat_node(state: State, config: RunnableConfig) -> dict:

    messages = trim_messages(
        state['messages'],
        strategy="last",
        token_counter=count_tokens_approximately,
        max_tokens=3000,
        start_on="human",
        end_on = ("human", "tool"),
        include_system=False
    )

    if config["configurable"]["mode"] == "document":
        system_prompt = DOCUMENT_CHAT_SYSTEM_PROMPT
    
    else:
        system_prompt = MAIN_CHAT_SYSTEM_PROMPT

    messages = [SystemMessage(content=system_prompt), *messages]

    response = await get_chat_model().ainvoke(messages, config={"configurable":{"model":config["configurable"]["model"], "model_provider":MODEL_PROVIDER[config["configurable"]["model"]]}})

    return {"messages":[response]}

async def tool_node(state: State, config: RunnableConfig) -> dict:
    
    results = []
    all_sources = dict()
    for call in state["messages"][-1].tool_calls:
        
        if call["name"] == retrieve_context.name:
            result, new_sources = await retrieve_context.ainvoke(call["args"], config)
            results.append(ToolMessage(content=result, tool_call_id=call["id"], artifact = {"sources": [{"document_id":key, **value} for key, value in new_sources.items()]}))
            
            for key in new_sources.keys():
                all_sources[key] = new_sources[key]
            
    return {"messages" : results, "sources" : [{"document_id":key, **value} for key, value in all_sources.items()]}

async def follow_up_generation(state: State, config: RunnableConfig) -> dict:
    messages = trim_messages(
            state['messages'],
            strategy="last",
            token_counter=count_tokens_approximately,
            max_tokens=500,
            start_on="human",
            end_on = ("human", "tool")
        )
    response = await get_followup_model().ainvoke([SystemMessage(content=FOLLOW_UP_QUESTIONS_PROMPT), *messages])
    return {"follow_up_questions": response.questions}
    
async def condition(state: State) -> Literal["tool_node", "title_node", END]:
    if state["messages"][-1].tool_calls:
        return "tool_node"
    
    elif state["require_chat_title"]:
        return "title_node"

    else:
        return END


async def build_chat_model(tenant_db_name: str):    
    workflow = StateGraph(State)

    workflow.add_node("chat_node", chat_node)
    workflow.add_node("tool_node", tool_node)
    workflow.add_node("title_node", title_node)
    workflow.add_node("follow_up_generation", follow_up_generation)

    workflow.add_edge(START, "chat_node")
    workflow.add_edge(START, "follow_up_generation")
    workflow.add_conditional_edges("chat_node", condition, ["tool_node", "title_node", END])
    workflow.add_edge("tool_node", "chat_node")
    workflow.add_edge("title_node", END)
    workflow.add_edge("follow_up_generation", END)
    checkpointer = await TenantSaver.create(tenant_db_name)
    return workflow.compile(checkpointer=checkpointer)
