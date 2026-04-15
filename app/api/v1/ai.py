from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status, Query, Path
from fastapi.responses import StreamingResponse
from fastapi.routing import APIRoute
from app.schemas.ai import ChatRequest, ChatDocumentRequest, ChatProjectRequest
from app.api.v1.deps import get_chat_model, get_tenant_name, get_checkpointer, get_tenant_db
from typing import Annotated
from app.api.v1.authz import assert_main_chat_access, assert_chat_read_access, assert_document_chat_access, assert_project_chat_access, get_current_user_claims

from sqlalchemy.orm import Session
from app.repositories.chat_repository import chat_repository
from app.services.ai.diff_service import diff_service
from app.services.ai.compliance_service import compliance_workflow

from langchain_core.messages import HumanMessage, AIMessageChunk
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from uuid import UUID
import json
import time

class LatencyRoute(APIRoute):
    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def custom_route_handler(request: Request) -> Response:
            start_time = time.time()
            
            response: Response = await original_route_handler(request)
            
            process_time = time.time() - start_time
            response.headers["X-Process-Time"] = str(process_time)
            
            print(f"[Latency] {request.url.path} - {process_time:.4f}s")
            
            return response

        return custom_route_handler

router = APIRouter(prefix="/ai", tags=["ai"], route_class=LatencyRoute)


@router.post("/chat/project/{project_id}/{thread_id}")
async def chat_project(
    request: ChatProjectRequest,
    project_id: str = Path(...),
    thread_id: UUID = Path(...),
    claims = Depends(assert_project_chat_access),
    model = Depends(get_chat_model),
    tenant_db_name = Depends(get_tenant_name)
):
    return StreamingResponse(chat_stream(request, thread_id, request.require_chat_title, model, tenant_db_name, filter={"project_id": project_id}))

@router.post("/chat/document/{document_id}/{thread_id}")
async def chat_document(
    request: ChatDocumentRequest,
    document_id: str = Path(...),
    thread_id: UUID = Path(...),
    claims = Depends(assert_document_chat_access),
    require_chat_title: Annotated[bool, Query()] = False,
    model = Depends(get_chat_model),
    tenant_db_name = Depends(get_tenant_name)
):
    return StreamingResponse(chat_stream(request, thread_id, require_chat_title, model, tenant_db_name, mode="document", filter={"document_id": document_id}))

@router.post("/chat/{thread_id}")
async def chat(
    request: ChatRequest,
    thread_id: UUID,
    claims = Depends(assert_main_chat_access),
    model = Depends(get_chat_model),
    tenant_name: str = Depends(get_tenant_name)
):
    return StreamingResponse(chat_stream(request, thread_id, request.require_chat_title, model, tenant_name, mode="main"), media_type="application/json")

def _persist_title(thread_id: UUID, title: str, tenant_name: str):
    """Save AI-generated title to the ChatTable."""
    try:
        from app.db.tenant_session import tenant_session_scope
        with tenant_session_scope(tenant_name) as db:
            chat_repository.update_title(thread_id=thread_id, title=title, db=db)
    except Exception:
        pass  # best-effort — don't break the stream


async def chat_stream(
    request, thread_id: UUID,
    require_chat_title:bool,
    model,
    tenant_name: str,
    mode: str = "main",
    filter:dict = None
):
    try:
        
        if request.model_name == 'claude-sonnet-4-6':

            async for mode, chunk in model.astream({
                "messages":[HumanMessage(request.message)],
                "require_chat_title": require_chat_title

            }, config={"configurable": {"thread_id": str(thread_id), "tenant_db_name": tenant_name, "model":request.model_name, "mode":mode, "filter": filter}}, stream_mode =["messages", "updates"]):
                
                if mode == "messages":
                    data, metadata = chunk
                    if isinstance(data, AIMessageChunk) and data.content:
                        for content in data.content:
                            if metadata["langgraph_node"] == "chat_node" and content["type"] == "text":
                                yield json.dumps({"answer": content["text"]}) + "\n"
                                
                if mode == "updates":
                    for node_update in chunk.values():
                        if isinstance(node_update, dict):
                            if "sources" in node_update and node_update["sources"]:
                                yield json.dumps({"sources": node_update["sources"]}) + "\n"
                            if "chat_title" in node_update and node_update["chat_title"]:
                                _persist_title(thread_id, node_update["chat_title"], tenant_name)
                                yield json.dumps({"title": node_update["chat_title"]}) + "\n"
                            if "follow_up_questions" in node_update and node_update["follow_up_questions"]:
                                yield json.dumps({"follow_up_questions": node_update["follow_up_questions"]}) + "\n"
        else:
            async for mode, chunk in model.astream({
                "messages":[HumanMessage(request.message)],
                "require_chat_title": require_chat_title

            }, config={"configurable": {"thread_id": str(thread_id), "tenant_db_name": tenant_name, "model":request.model_name, "mode":mode, "filter": filter}}, stream_mode =["messages", "updates"]):
                
                if mode == "messages":
                    data, metadata = chunk
                    if isinstance(data, AIMessageChunk) and data.content:
                        if metadata["langgraph_node"] == "chat_node":
                            yield json.dumps({"answer": data.content}) + "\n"
                
                if mode == "updates":
                    for node_update in chunk.values():
                        if isinstance(node_update, dict):
                            if "sources" in node_update and node_update["sources"]:
                                yield json.dumps({"sources": node_update["sources"]}) + "\n"
                            if "chat_title" in node_update and node_update["chat_title"]:
                                _persist_title(thread_id, node_update["chat_title"], tenant_name)
                                yield json.dumps({"title": node_update["chat_title"]}) + "\n"
                            if "follow_up_questions" in node_update and node_update["follow_up_questions"]:
                                yield json.dumps({"follow_up_questions": node_update["follow_up_questions"]}) + "\n"
    
    except:
        fallback_model = "claude-sonnet-4-6" if request.model_name == "gpt-5" else "gpt-5"
        if fallback_model == 'claude-sonnet-4-6':

            async for mode, chunk in model.astream({
                "messages":[HumanMessage(request.message)],
                "require_chat_title": require_chat_title

            }, config={"configurable": {"thread_id": str(thread_id), "tenant_db_name": tenant_name, "model":fallback_model, "mode":mode, "filter": filter}}, stream_mode =["messages", "updates"]):
                
                if mode == "messages":
                    data, metadata = chunk
                    if isinstance(data, AIMessageChunk) and data.content:
                        for content in data.content:
                            if metadata["langgraph_node"] == "chat_node" and content["type"] == "text":
                                yield json.dumps({"answer": content["text"]}) + "\n"
                                
                if mode == "updates":
                    for node_update in chunk.values():
                        if isinstance(node_update, dict):
                            if "sources" in node_update and node_update["sources"]:
                                yield json.dumps({"sources": node_update["sources"]}) + "\n"
                            if "chat_title" in node_update and node_update["chat_title"]:
                                _persist_title(thread_id, node_update["chat_title"], tenant_name)
                                yield json.dumps({"title": node_update["chat_title"]}) + "\n"
                            if "follow_up_questions" in node_update and node_update["follow_up_questions"]:
                                yield json.dumps({"follow_up_questions": node_update["follow_up_questions"]}) + "\n"
        else:
            async for mode, chunk in model.astream({
                "messages":[HumanMessage(request.message)],
                "require_chat_title": require_chat_title

            }, config={"configurable": {"thread_id": str(thread_id), "tenant_db_name": tenant_name, "model":fallback_model, "mode":mode, "filter": filter}}, stream_mode =["messages", "updates"]):
                
                if mode == "messages":
                    data, metadata = chunk
                    if isinstance(data, AIMessageChunk) and data.content:
                        if metadata["langgraph_node"] == "chat_node":
                            yield json.dumps({"answer": data.content}) + "\n"
                
                if mode == "updates":
                    for node_update in chunk.values():
                        if isinstance(node_update, dict):
                            if "sources" in node_update and node_update["sources"]:
                                yield json.dumps({"sources": node_update["sources"]}) + "\n"
                            if "chat_title" in node_update and node_update["chat_title"]:
                                _persist_title(thread_id, node_update["chat_title"], tenant_name)
                                yield json.dumps({"title": node_update["chat_title"]}) + "\n"
                            if "follow_up_questions" in node_update and node_update["follow_up_questions"]:
                                yield json.dumps({"follow_up_questions": node_update["follow_up_questions"]}) + "\n"
    
                    
async def fetch_messages(
    thread_id: UUID,
    checkpointer: AsyncPostgresSaver,
    limit: int = 50,
    offset: int = 0,
):
    result = await checkpointer.aget_tuple(config={"configurable": {"thread_id": str(thread_id)}})
    if result is None:
        return {"messages": [], "total": 0, "has_more": False}
    messages = []
    sources = []

    for msg in result.checkpoint.get("channel_values", {}).get("messages", []):
        if msg.type == "human":
            messages.append({"role":"user", "content":msg.content})

        elif msg.type == "ai" and msg.content:
            if isinstance(msg.content, str):
                messages.append({"role":"assistant", "content":msg.content, "sources":sources.copy()})
                sources.clear()

            else:
                content = ''
                for msg in msg.content:
                    if msg.get("type") == "text":
                        content += msg.get("text", "")
                
                if content:
                    messages.append({"role":"assistant", "content":content, "sources":sources.copy()})
                    sources.clear()
                

        elif msg.type == "tool" and msg.artifact:
            for source in msg.artifact["sources"]:
                sources.append(source)

    total = len(messages)
    start = max(0, total - offset - limit)
    end = total - offset if offset > 0 else total
    sliced = messages[start:end]
    has_more = start > 0

    return {"messages": sliced, "total": total, "has_more": has_more}

@router.get("/chat/{thread_id}")
async def get_chat_history(
    thread_id: UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    claims = Depends(assert_chat_read_access),
    checkpointer: AsyncPostgresSaver = Depends(get_checkpointer),
):
    return await fetch_messages(thread_id, checkpointer, limit, offset)

@router.delete("/chat/{thread_id}")
async def delete_chat(
    thread_id: UUID, claims = Depends(assert_chat_read_access),
    checkpointer = Depends(get_checkpointer),
    db: Session = Depends(get_tenant_db)
):
    try:
        await checkpointer.adelete(thread_id=str(thread_id))
        chat_repository.delete_thread(thread_id=thread_id, db=db)
        return {"message": "Chat deleted successfully"}
    
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e))


@router.get("/threads")
async def get_chat_threads(
    claims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db)
):
    return chat_repository.get_main_thread_list_by_user_id(claims.user_id, db)

@router.get("/threads/project/{project_id}")
async def get_chat_threads_project(
    project_id: str = Path(...),
    claims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db)
):
    threads = chat_repository.get_project_threads_with_metadata(claims.user_id, project_id, db)
    return [
        {
            "thread_id": str(t.thread_id),
            "title": t.title,
            "created_at": t.created_at.isoformat() if t.created_at else None,
            "updated_at": t.updated_at.isoformat() if t.updated_at else None,
        }
        for t in threads
    ]

@router.get("/threads/document/{document_id}")
async def get_chat_threads_document(
    document_id: str = Path(...),
    claims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db)
):
    return chat_repository.get_document_thread_list_by_user_id(claims.user_id, document_id, db)

@router.get("/threads/projects")
async def get_chat_threads_projects(
    claims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db)
):
    return chat_repository.get_all_projects_thread_list_by_user_id(claims.user_id, db)

@router.get("/threads/documents")
async def get_chat_threads_documents(
    claims = Depends(get_current_user_claims),
    db: Session = Depends(get_tenant_db)
):
    return chat_repository.get_all_documents_thread_list_by_user_id(claims.user_id, db)

@router.patch("/chat/{thread_id}/title")
async def update_chat_title(
    thread_id: UUID,
    request: Request,
    claims = Depends(assert_chat_read_access),
    db: Session = Depends(get_tenant_db),
):
    body = await request.json()
    title = body.get("title", "").strip()
    if not title:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Title is required")
    chat_repository.update_title(thread_id=thread_id, title=title, db=db)
    return {"message": "Title updated"}


@router.post("/compliance/{document_id}")
async def check_compliance(
    document_id: str = Path(...),
    claims = Depends(get_current_user_claims),
    tenant_db_name: str = Depends(get_tenant_name),
):
    return StreamingResponse(report_stream(document_id, tenant_db_name), media_type="application/json")

async def report_stream(
    document_id: str,  
    tenant_db_name: str, 
):
    
    async for mode, chunk in compliance_workflow.astream({
            "document_id": document_id,
            "chunk_text": "",
            "compliance_items": [],
            "suggestions": [],
            "summary": "",
            "report": "",
        },
        config={"configurable": {"tenant_db_name": tenant_db_name}}, stream_mode =["messages", "updates"]):
        
        if mode == "messages":
            data, metadata = chunk
            if isinstance(data, AIMessageChunk) and data.content:
                if metadata["langgraph_node"] == "generate_report":
                    yield json.dumps({"content": data.content}) + "\n"
        
        if mode == "updates":
            for node_update in chunk.values():
                if isinstance(node_update, dict):
                    pass