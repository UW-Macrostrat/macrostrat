"""
Reading and deleting stored columns.

`GET /columns` mirrors API v2's short `/columns` response. Each read runs as the
caller (`AppDatabase.as_caller`): the query is the same for everyone, and
row-level security decides which columns it returns.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import text

from api.database import DatabaseDep, set_audit_actor
from api.models.columns import (
    ColumnDetail,
    ColumnFeature,
    ColumnFeatureCollection,
    ColumnFormat,
    ColumnsData,
    ColumnsResponse,
    ColumnSummary,
    ColumnUnit,
    Deleted,
)
from api.routes.projects import caller, require_project_role, require_user
from api.routes.security import (
    ADMIN_POSTGREST_ROLE,
    TokenData,
    audit_actor,
    get_user_token_from_cookie,
)

router = APIRouter(prefix="/columns", tags=["columns"])

# API v2's short SELECT (`services/api-v2/v2/columns.ts`)
COLUMN_FIELDS = """
  cols.id AS col_id,
  cols.col_name,
  col_groups.col_group_long AS col_group,
  col_groups.id AS col_group_id,
  cols.col AS group_col_id,
  cols.lat,
  cols.lng,
  round(cols.col_area::numeric, 1) AS col_area,
  cols.project_id,
  cols.col_type::text AS col_type,
  cols.status_code::text AS status_code,
  coalesce(
    (SELECT array_agg(DISTINCT r.ref_id) FROM macrostrat.col_refs r
     WHERE r.col_id = cols.id),
    '{}'
  ) AS refs
"""

# A point-located column has no `col_areas` row, as in API v2
GEOMETRY_FIELD = """,
  ST_AsGeoJSON(coalesce(
    (SELECT a.col_area FROM macrostrat.col_areas a WHERE a.col_id = cols.id LIMIT 1),
    cols.coordinate
  ))::json AS geometry
"""

COLUMN_SOURCE = """
  FROM macrostrat.cols
  LEFT JOIN macrostrat.col_groups ON col_groups.id = cols.col_group_id
"""


def int_list(value: str | None, name: str) -> list[int] | None:
    if value is None:
        return None
    try:
        return [int(v) for v in value.split(",")]
    except ValueError:
        raise HTTPException(status_code=422, detail=f"`{name}` takes integer ids")


@router.get("")
async def list_columns(
    database: DatabaseDep,
    response: Response,
    project_id: str | None = Query(None, description="Ids, or `all`"),
    status_code: str = Query("active", description="One or more, comma-separated"),
    col_id: str | None = None,
    col_group_id: str | None = None,
    member: Literal["me"] | None = Query(
        None, description="`me`: every column in the caller's projects"
    ),
    format: ColumnFormat = "json",
    token: TokenData | None = Depends(get_user_token_from_cookie),
) -> ColumnsResponse:
    """Columns as API v2's short response gives them.

    Child projects are included with their parents. With none of `project_id`,
    `col_id`, `col_group_id` or `member`, the core projects are returned.
    """
    if member == "me" and token is None:
        raise HTTPException(status_code=401, detail="Not authenticated")

    where = ["cols.status_code::text = ANY(:status_codes)"]
    params: dict = {"status_codes": status_code.split(",")}

    col_ids = int_list(col_id, "col_id")
    col_group_ids = int_list(col_group_id, "col_group_id")
    if col_ids is not None:
        where.append("cols.id = ANY(:col_ids)")
        params["col_ids"] = col_ids
    if col_group_ids is not None:
        where.append("cols.col_group_id = ANY(:col_group_ids)")
        params["col_group_ids"] = col_group_ids

    if member == "me":
        where.append(
            "cols.project_id IN"
            " (SELECT project_id FROM macrostrat.current_project_roles())"
        )
    elif project_id is not None and project_id != "all":
        where.append(
            "cols.project_id = ANY("
            "macrostrat.flattened_project_ids(CAST(:project_ids AS integer[])))"
        )
        params["project_ids"] = int_list(project_id, "project_id")
    elif project_id is None and col_ids is None and col_group_ids is None:
        where.append("cols.project_id = ANY(macrostrat.core_project_ids())")

    fields = COLUMN_FIELDS
    if format == "geojson":
        fields += GEOMETRY_FIELD
    sql = (
        f"SELECT {fields} {COLUMN_SOURCE} WHERE {' AND '.join(where)} ORDER BY cols.id"
    )

    async with caller(database, token) as conn:
        rows = (await conn.execute(text(sql), params)).mappings().all()

    if format == "geojson":
        data = ColumnFeatureCollection(
            features=[
                ColumnFeature(geometry=row["geometry"], properties=ColumnSummary(**row))
                for row in rows
            ]
        )
    else:
        data = [ColumnSummary(**row) for row in rows]

    if token is not None:
        response.headers["Cache-Control"] = "private"
    return ColumnsResponse(success=ColumnsData(data=data))


@router.get("/{col_id:int}")
async def get_column(
    col_id: int,
    database: DatabaseDep,
    response: Response,
    token: TokenData | None = Depends(get_user_token_from_cookie),
) -> ColumnDetail:
    """One column, with its footprint and the caller's role in its project."""
    async with caller(database, token) as conn:
        row = (
            (
                await conn.execute(
                    text(
                        f"SELECT {COLUMN_FIELDS} {GEOMETRY_FIELD},"
                        " p.project, p.is_private, r.role"
                        f" {COLUMN_SOURCE}"
                        " JOIN macrostrat.projects p ON p.id = cols.project_id"
                        " LEFT JOIN macrostrat.current_project_roles() r"
                        "   ON r.project_id = cols.project_id"
                        " WHERE cols.id = :col_id"
                    ),
                    {"col_id": col_id},
                )
            )
            .mappings()
            .first()
        )
    if row is None:
        raise HTTPException(status_code=404, detail=f"Column {col_id} not found")
    column = ColumnDetail(**row)
    if token is not None:
        response.headers["Cache-Control"] = "private"
        if token.role == ADMIN_POSTGREST_ROLE:
            column.role = "admin"
    return column


@router.get("/{col_id:int}/units")
async def get_column_units(
    col_id: int,
    database: DatabaseDep,
    response: Response,
    token: TokenData | None = Depends(get_user_token_from_cookie),
) -> list[ColumnUnit]:
    """A column's units, in order of position."""
    async with caller(database, token) as conn:
        found = await conn.scalar(
            text("SELECT id FROM macrostrat.cols WHERE id = :col_id"),
            {"col_id": col_id},
        )
        if found is None:
            raise HTTPException(status_code=404, detail=f"Column {col_id} not found")
        rows = await conn.execute(
            text(
                "SELECT u.id AS unit_id, u.section_id, u.col_id,"
                " u.strat_name AS unit_name, u.color::text AS color,"
                " u.outcrop::text AS outcrop, u.position_bottom, u.position_top,"
                " u.min_thick, u.max_thick, l.t_age, l.b_age, l.t_int_name,"
                " l.b_int_name, u.orig_id,"
                " (SELECT min(s.strat_name_id) FROM macrostrat.unit_strat_names s"
                "  WHERE s.unit_id = u.id) AS strat_name_id"
                " FROM macrostrat.units u"
                " LEFT JOIN macrostrat.lookup_units l ON l.unit_id = u.id"
                " WHERE u.col_id = :col_id"
                " ORDER BY u.position_bottom, u.id"
            ),
            {"col_id": col_id},
        )
        units = [ColumnUnit(**row) for row in rows.mappings()]
    if token is not None:
        response.headers["Cache-Control"] = "private"
    return units


@router.delete("/{col_id:int}")
async def delete_column(
    col_id: int,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> Deleted:
    """Delete a column with its sections and units. Needs the editor role."""
    async with database.async_connection() as conn:
        project_id = await conn.scalar(
            text("SELECT project_id FROM macrostrat.cols WHERE id = :col_id"),
            {"col_id": col_id},
        )
        if project_id is None:
            raise HTTPException(status_code=404, detail=f"Column {col_id} not found")
        try:
            await require_project_role(conn, token, project_id, "editor")
        except HTTPException as err:
            # A private project's 404 should name the column that was asked for
            if err.status_code == 404:
                raise HTTPException(
                    status_code=404, detail=f"Column {col_id} not found"
                )
            raise
        await set_audit_actor(conn, audit_actor(token))
        await conn.execute(
            text("DELETE FROM macrostrat.cols WHERE id = :col_id"), {"col_id": col_id}
        )
    return Deleted(deleted=col_id)
