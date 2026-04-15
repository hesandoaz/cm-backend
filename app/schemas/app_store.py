from pydantic import BaseModel


class ToggleAppRequest(BaseModel):
    enabled: bool


class ProjectAppResponse(BaseModel):
    id: str
    project_id: str
    app_id: str
    enabled: bool
    enabled_by: str
    created_at: str
    updated_at: str
