from pydantic import BaseModel


class SearchResultProject(BaseModel):
    id: str
    name: str


class SearchResultDocument(BaseModel):
    id: str
    project_id: str
    project_name: str
    title: str
    file_name: str
    folder_name: str
    status: str


class SearchResultTask(BaseModel):
    id: str
    project_id: str
    project_name: str
    board_id: str
    board_name: str
    name: str
    status: str
    priority: str | None = None


class SearchResultContentMatch(BaseModel):
    document_id: str
    project_id: str
    project_name: str
    title: str
    snippet: str


class SearchResultFolder(BaseModel):
    id: str
    project_id: str
    project_name: str
    name: str
    path: str


class RecentTaskItem(BaseModel):
    id: str
    project_id: str
    project_name: str
    board_id: str
    board_name: str
    name: str
    status: str
    priority: str | None = None


class RecentsResponse(BaseModel):
    recent_tasks: list[RecentTaskItem] = []


class GlobalSearchResponse(BaseModel):
    projects: list[SearchResultProject] = []
    documents: list[SearchResultDocument] = []
    tasks: list[SearchResultTask] = []
    folders: list[SearchResultFolder] = []
    content_matches: list[SearchResultContentMatch] = []
