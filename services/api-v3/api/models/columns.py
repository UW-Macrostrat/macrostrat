"""The contract for the `/projects` and `/columns` routes.

Column lists keep API v2's shape, wrapper included, so a client reading
`/api/v2/columns` reads `/api/v3/columns` unchanged.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

MemberRole = Literal["owner", "editor", "viewer"]
#: What a caller may do in a project: a member's role, or `admin`.
ProjectRole = Literal["admin", "owner", "editor", "viewer"]

ColumnFormat = Literal["json", "geojson"]


# --- Projects ---


class ProjectCreate(BaseModel):
    project: str = Field(..., min_length=1, description="The project's name")
    descrip: str = ""
    timescale_id: int | None = None
    #: Derived from the name when omitted.
    slug: str | None = Field(None, pattern=r"^[a-z0-9][a-z0-9-]*$")


class ProjectUpdate(BaseModel):
    project: str | None = Field(None, min_length=1)
    descrip: str | None = None
    timescale_id: int | None = None
    #: Publishing is one way: a public project cannot be made private here.
    is_private: Literal[False] | None = None


class Project(BaseModel):
    project_id: int
    project: str
    slug: str
    descrip: str
    timescale_id: int
    is_private: bool
    is_composite: bool
    #: The caller's role, or null for a public project they have no part in.
    role: ProjectRole | None = None
    t_cols: int = Field(0, description="Columns in the project")


class ProjectMember(BaseModel):
    user_id: int
    name: str | None = None
    role: MemberRole
    added_on: datetime


class ProjectMemberUpdate(BaseModel):
    role: MemberRole


# --- Columns ---


class ColumnSummary(BaseModel):
    """A column as API v2's short response gives it."""

    col_id: int
    col_name: str
    col_group: str | None = None
    col_group_id: int | None = None
    group_col_id: float
    lat: float
    lng: float
    col_area: float
    project_id: int
    col_type: str
    status_code: str
    refs: list[int] = []


class ColumnFeature(BaseModel):
    type: Literal["Feature"] = "Feature"
    geometry: dict[str, Any] | None
    properties: ColumnSummary


class ColumnFeatureCollection(BaseModel):
    type: Literal["FeatureCollection"] = "FeatureCollection"
    features: list[ColumnFeature]


class ColumnsData(BaseModel):
    v: int = 3
    license: str = "CC-BY 4.0"
    data: list[ColumnSummary] | ColumnFeatureCollection


class ColumnsResponse(BaseModel):
    """API v2's `{success: {…}}` wrapper."""

    success: ColumnsData


class ColumnDetail(ColumnSummary):
    project: str
    is_private: bool
    #: The caller's role in the column's project.
    role: ProjectRole | None = None
    geometry: dict[str, Any] | None = None


class ColumnUnit(BaseModel):
    unit_id: int
    section_id: int | None = None
    col_id: int
    unit_name: str
    color: str
    outcrop: str
    position_bottom: float
    position_top: float
    min_thick: float | None = None
    max_thick: float | None = None
    #: Ages come from the unit lookup, and are null until it is rebuilt.
    t_age: float | None = None
    b_age: float | None = None
    t_int_name: str | None = None
    b_int_name: str | None = None
    strat_name_id: int | None = None
    orig_id: str | None = None


class Deleted(BaseModel):
    deleted: int
