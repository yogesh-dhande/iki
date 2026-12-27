"""API vocabulary shared by the protocol and entry template libraries."""

from typing import Literal
from uuid import UUID

from ninja import Field

from iki_server.api.inputs import RequestBody


class NotebookSharing(RequestBody):
    scope: Literal["project", "projects", "deployment"] = Field(
        description="Owning project only, selected projects, or all projects in the deployment."
    )
    projects: list[UUID] = Field(
        default_factory=list,
        max_length=200,
        description="Project IDs when the scope is projects. Leave empty for other scopes.",
    )
