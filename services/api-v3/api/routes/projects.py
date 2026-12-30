"""
`/projects`: projects a signed-in user creates, shares and publishes.

Reads run as the caller (`AppDatabase.as_caller`), so row-level security decides
which projects appear. Writes check the caller's role in the project here, then
run as the owner.
"""

import re
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection

from api.database import DatabaseDep, set_audit_actor
from api.models.columns import (
    Deleted,
    Project,
    ProjectCreate,
    ProjectMember,
    ProjectMemberUpdate,
    ProjectUpdate,
)
from api.routes.security import (
    ADMIN_POSTGREST_ROLE,
    TokenData,
    audit_actor,
    get_user_token_from_cookie,
)

router = APIRouter(prefix="/projects", tags=["projects"])

ROLE_RANK = {"viewer": 1, "editor": 2, "owner": 3, "admin": 4}

# As the importer's `get_or_create_project` sets it
DEFAULT_TIMESCALE_ID = 1

PROJECT_FIELDS = """
  p.id AS project_id, p.project, p.slug, p.descrip, p.timescale_id, p.is_private,
  coalesce(p.is_composite, false) AS is_composite,
  (SELECT count(*) FROM macrostrat.cols c WHERE c.project_id = p.id) AS t_cols
"""


def require_user(
    token: TokenData | None = Depends(get_user_token_from_cookie),
) -> TokenData:
    if token is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return token


def caller(database, token: TokenData | None):
    """A transaction that reads as `token`'s user, or anonymously without one."""
    if token is None:
        return database.as_caller()
    return database.as_caller(token.sub, token.role)


async def user_id_for(conn: AsyncConnection, token: TokenData) -> int:
    user_id = await conn.scalar(
        text('SELECT id FROM macrostrat_auth."user" WHERE sub = :sub'),
        {"sub": token.sub},
    )
    if user_id is None:
        raise HTTPException(status_code=401, detail="Unknown user")
    return user_id


async def project_role(
    conn: AsyncConnection, token: TokenData, project_id: int
) -> str | None:
    """What `token`'s user may do in a project. `conn` must read as the owner."""
    if token.role == ADMIN_POSTGREST_ROLE:
        return "admin"
    return await conn.scalar(
        text(
            "SELECT m.role FROM macrostrat_auth.project_member m"
            ' JOIN macrostrat_auth."user" u ON u.id = m.user_id'
            " WHERE u.sub = :sub AND m.project_id = :project_id"
        ),
        {"sub": token.sub, "project_id": project_id},
    )


async def require_project_role(
    conn: AsyncConnection, token: TokenData, project_id: int, at_least: str
) -> str:
    """The caller's role, or a 404 for a project they cannot see and a 403 otherwise."""
    role = await project_role(conn, token, project_id)
    if role is None:
        is_private = await conn.scalar(
            text("SELECT is_private FROM macrostrat.projects WHERE id = :id"),
            {"id": project_id},
        )
        # A stranger learns nothing about a private project, its existence included
        if is_private is None or is_private:
            raise HTTPException(status_code=404, detail="Project not found")
    if role is None or ROLE_RANK[role] < ROLE_RANK[at_least]:
        raise HTTPException(
            status_code=403, detail=f"This needs the {at_least} role in the project"
        )
    return role


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def with_admin_role(row, token: TokenData | None) -> Project:
    project = Project(**row)
    if token is not None and token.role == ADMIN_POSTGREST_ROLE:
        project.role = "admin"
    return project


@router.get("")
async def list_projects(
    database: DatabaseDep,
    response: Response,
    member: Literal["me"] | None = None,
    token: TokenData | None = Depends(get_user_token_from_cookie),
) -> list[Project]:
    """Every project the caller can see, or with `member=me` only their own."""
    if member == "me" and token is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    async with caller(database, token) as conn:
        rows = await conn.execute(
            text(
                f"SELECT {PROJECT_FIELDS}, r.role FROM macrostrat.projects p"
                " LEFT JOIN macrostrat.current_project_roles() r ON r.project_id = p.id"
                " WHERE (NOT :mine OR r.role IS NOT NULL) ORDER BY p.id"
            ),
            {"mine": member == "me"},
        )
        projects = [with_admin_role(row, token) for row in rows.mappings()]
    if token is not None:
        response.headers["Cache-Control"] = "private"
    return projects


@router.post("", status_code=201)
async def create_project(
    body: ProjectCreate,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> Project:
    """Create a private project owned by the caller, with a `Default` column group."""
    slug = body.slug or slugify(body.project)
    if not slug:
        raise HTTPException(status_code=422, detail="The project needs a slug")
    try:
        async with database.async_connection() as conn:
            user_id = await user_id_for(conn, token)
            await set_audit_actor(conn, audit_actor(token))
            row = (
                (
                    await conn.execute(
                        text(
                            "INSERT INTO macrostrat.projects AS p"
                            " (project, descrip, timescale_id, slug, is_private)"
                            " VALUES (:project, :descrip, :timescale_id, :slug, true)"
                            f" RETURNING {PROJECT_FIELDS}"
                        ),
                        {
                            "project": body.project,
                            "descrip": body.descrip,
                            "timescale_id": body.timescale_id or DEFAULT_TIMESCALE_ID,
                            "slug": slug,
                        },
                    )
                )
                .mappings()
                .one()
            )
            await conn.execute(
                text(
                    "INSERT INTO macrostrat_auth.project_member"
                    " (project_id, user_id, role, added_by)"
                    " VALUES (:project_id, :user_id, 'owner', :user_id)"
                ),
                {"project_id": row["project_id"], "user_id": user_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO macrostrat.col_groups"
                    " (project_id, col_group, col_group_long)"
                    " VALUES (:project_id, 'Default', 'Default')"
                ),
                {"project_id": row["project_id"]},
            )
    except IntegrityError as err:
        if "projects_slug_key" in str(err.orig):
            raise HTTPException(status_code=409, detail=f"The slug {slug!r} is taken")
        raise HTTPException(status_code=422, detail="Unknown timescale")
    return Project(**row, role="owner")


@router.patch("/{project_id}")
async def update_project(
    project_id: int,
    body: ProjectUpdate,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> Project:
    """Rename or describe a project, or publish it with `is_private: false`."""
    changes = body.model_dump(exclude_none=True)
    async with database.async_connection() as conn:
        role = await require_project_role(conn, token, project_id, "owner")
        await set_audit_actor(conn, audit_actor(token))
        # Column names come from the model's fields, never from the request
        assignments = ", ".join(f"{field} = :{field}" for field in changes)
        if assignments:
            await conn.execute(
                text(f"UPDATE macrostrat.projects SET {assignments} WHERE id = :id"),
                {**changes, "id": project_id},
            )
        row = (
            (
                await conn.execute(
                    text(
                        f"SELECT {PROJECT_FIELDS} FROM macrostrat.projects p"
                        " WHERE p.id = :id"
                    ),
                    {"id": project_id},
                )
            )
            .mappings()
            .one()
        )
    return Project(**row, role=role)


@router.delete("/{project_id}")
async def delete_project(
    project_id: int,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> Deleted:
    """Delete a private project and its columns. A published project stays."""
    async with database.async_connection() as conn:
        await require_project_role(conn, token, project_id, "owner")
        await set_audit_actor(conn, audit_actor(token))
        deleted = await conn.scalar(
            text(
                "DELETE FROM macrostrat.projects WHERE id = :id AND is_private"
                " RETURNING id"
            ),
            {"id": project_id},
        )
    if deleted is None:
        raise HTTPException(
            status_code=409, detail="Only a private project can be deleted"
        )
    return Deleted(deleted=deleted)


# --- Members ---


@router.get("/{project_id}/members")
async def list_members(
    project_id: int,
    database: DatabaseDep,
    response: Response,
    token: TokenData = Depends(require_user),
) -> list[ProjectMember]:
    async with database.async_connection() as conn:
        await require_project_role(conn, token, project_id, "viewer")
        rows = await conn.execute(
            text(
                "SELECT m.user_id, coalesce(u.display_name, u.name) AS name,"
                " m.role, m.added_on FROM macrostrat_auth.project_member m"
                ' JOIN macrostrat_auth."user" u ON u.id = m.user_id'
                " WHERE m.project_id = :project_id ORDER BY m.added_on"
            ),
            {"project_id": project_id},
        )
        members = [ProjectMember(**row) for row in rows.mappings()]
    response.headers["Cache-Control"] = "private"
    return members


async def require_another_owner(conn: AsyncConnection, project_id: int, user_id: int):
    """Refuse a change that would leave the project without an owner."""
    others = await conn.scalar(
        text(
            "SELECT count(*) FROM macrostrat_auth.project_member"
            " WHERE project_id = :project_id AND role = 'owner'"
            " AND user_id != :user_id"
        ),
        {"project_id": project_id, "user_id": user_id},
    )
    if others == 0:
        raise HTTPException(status_code=409, detail="A project keeps one owner")


@router.put("/{project_id}/members/{user_id}")
async def set_member(
    project_id: int,
    user_id: int,
    body: ProjectMemberUpdate,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> ProjectMember:
    """Add a member, or change a member's role."""
    try:
        async with database.async_connection() as conn:
            await require_project_role(conn, token, project_id, "owner")
            if body.role != "owner":
                await require_another_owner(conn, project_id, user_id)
            await set_audit_actor(conn, audit_actor(token))
            added_by = await user_id_for(conn, token)
            row = (
                (
                    await conn.execute(
                        text(
                            "INSERT INTO macrostrat_auth.project_member AS m"
                            " (project_id, user_id, role, added_by)"
                            " VALUES (:project_id, :user_id, :role, :added_by)"
                            " ON CONFLICT (project_id, user_id)"
                            " DO UPDATE SET role = EXCLUDED.role"
                            " RETURNING m.user_id, m.role, m.added_on"
                        ),
                        {
                            "project_id": project_id,
                            "user_id": user_id,
                            "role": body.role,
                            "added_by": added_by,
                        },
                    )
                )
                .mappings()
                .one()
            )
    except IntegrityError:
        raise HTTPException(status_code=404, detail=f"No user {user_id}")
    return ProjectMember(**row)


@router.delete("/{project_id}/members/{user_id}")
async def remove_member(
    project_id: int,
    user_id: int,
    database: DatabaseDep,
    token: TokenData = Depends(require_user),
) -> Deleted:
    async with database.async_connection() as conn:
        await require_project_role(conn, token, project_id, "owner")
        await require_another_owner(conn, project_id, user_id)
        await set_audit_actor(conn, audit_actor(token))
        deleted = await conn.scalar(
            text(
                "DELETE FROM macrostrat_auth.project_member"
                " WHERE project_id = :project_id AND user_id = :user_id"
                " RETURNING user_id"
            ),
            {"project_id": project_id, "user_id": user_id},
        )
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"No member {user_id}")
    return Deleted(deleted=deleted)
