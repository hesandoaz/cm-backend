import uuid
from pydantic import BaseModel
from typing import List, Optional, Annotated, Literal
from langchain_core.messages import BaseMessage
from uuid import UUID

class ChatRequest(BaseModel):
    message: str
    require_chat_title: bool = False
    model_name: Literal["gpt-5", "gpt-5-mini", "gemini-2.5-flash", "gemini-2.5-pro", "claude-sonnet-4-6"] = "claude-sonnet-4-6"

class ChatProjectRequest(BaseModel):
    message: str
    require_chat_title: bool = False
    model_name: Literal["gpt-5", "gpt-5-mini", "gemini-2.5-flash", "gemini-2.5-pro", "claude-sonnet-4-6"] = "claude-sonnet-4-6"

class ChatDocumentRequest(BaseModel):
    message: str
    model_name: Literal["gpt-5", "gpt-5-mini", "gemini-2.5-flash", "gemini-2.5-pro", "claude-sonnet-4-6"] = "claude-sonnet-4-6"