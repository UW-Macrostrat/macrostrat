"""Private projects: `/projects` and the column reads, with row-level security
deciding what each caller sees. Runs against a database templated from the
schema-only test database."""

import asyncio

from fastapi.testclient import TestClient
from pytest import fixture
from sqlalchemy import text

from api.app import app
from api.database import AppDatabase, get_database
from api.routes.security import TokenData, get_user_token_from_cookie
from macrostrat.database.utils import template_database

ALICE = TokenData(sub="0000-0000-0000-0001", role="web_user")
BOB = TokenData(sub="0000-0000-0000-0002", role="web_user")
PUBLIC_COL = 1
PRIVATE_COL = 2

SETUP = [
    # The minimal build stops before the permissions file that grants these
    "GRANT USAGE ON SCHEMA macrostrat TO web_anon",
    "GRANT SELECT ON ALL TABLES IN SCHEMA macrostrat TO web_anon",
    'INSERT INTO macrostrat_auth."user" (id, sub, name, role) VALUES'
    " (1, '0000-0000-0000-0001', 'Alice', 'user'),"
    " (2, '0000-0000-0000-0002', 'Bob', 'user')",
    "INSERT INTO macrostrat.projects (id, slug, project, descrip, timescale_id)"
    " VALUES (1, 'public', 'Public', 'Public', 11)",
    "SELECT setval('macrostrat.projects_id_seq', 10)",
    "INSERT INTO macrostrat.col_groups (id, col_group, col_group_long, project_id)"
    " VALUES (1, 'P', 'Public', 1)",
    "SELECT setval('macrostrat.col_groups_id_seq', 10)",
    "INSERT INTO macrostrat.cols (id, col_group_id, project_id, status_code,"
    " col_type, col_position, col, col_name, lat, lng, col_area, created, coordinate)"
    " VALUES (1, 1, 1, 'active', 'column', '', 1, 'Public column', 5, 5, 0, now(),"
    " ST_SetSRID(ST_MakePoint(5, 5), 4326))",
]

ADD_PRIVATE_COLUMN = [
    "INSERT INTO macrostrat.cols (id, col_group_id, project_id, status_code,"
    " col_type, col_position, col, col_name, lat, lng, col_area, created, coordinate)"
    " SELECT 2, g.id, g.project_id, 'active', 'column', '', 1, 'Private column',"
    " 6, 6, 0, now(), ST_SetSRID(ST_MakePoint(6, 6), 4326)"
    " FROM macrostrat.col_groups g WHERE g.project_id = :project_id",
    "INSERT INTO macrostrat.units (id, strat_name, color, outcrop, position_bottom,"
    " position_top, col_id, fo, lo)"
    " SELECT 1, 'Secret Formation', '', '', 1, 0, 2, min(id), min(id)"
    " FROM macrostrat.intervals",
]

caller = {"token": None}


@fixture(scope="module")
def database(test_db_macrostrat_schema_only):
    with template_database(
        test_db_macrostrat_schema_only, close_source_connections=True
    ) as engine:
        database = AppDatabase(engine.url.render_as_string(hide_password=False))
        with database.sync_connection() as conn:
            for statement in SETUP:
                conn.execute(text(statement))
        yield database
        database.sync.engine.dispose()


@fixture(scope="module")
def client(database):
    app.dependency_overrides[get_database] = lambda: database
    app.dependency_overrides[get_user_token_from_cookie] = lambda: caller["token"]
    # Not entered as a context manager, so the app's own database isn't opened
    yield TestClient(app)
    app.dependency_overrides.clear()


def as_user(token):
    caller["token"] = token


def column_ids(client, query):
    res = client.get(f"/columns?{query}")
    assert res.status_code == 200, res.text
    return {c["col_id"] for c in res.json()["success"]["data"]}


@fixture(scope="module")
def project_id(client, database):
    """Alice's private project, holding one column with one unit."""
    as_user(ALICE)
    res = client.post(
        "/projects", json={"project": "Alice's sections", "timescale_id": 11}
    )
    assert res.status_code == 201, res.text
    project = res.json()
    assert project["is_private"] and project["role"] == "owner"
    assert project["slug"] == "alice-s-sections"
    with database.sync_connection() as conn:
        for statement in ADD_PRIVATE_COLUMN:
            conn.execute(text(statement), {"project_id": project["project_id"]})
    return project["project_id"]


def test_creating_needs_a_session(client):
    as_user(None)
    assert client.post("/projects", json={"project": "Nope"}).status_code == 401


def test_owner_sees_the_private_column(client, project_id):
    as_user(ALICE)
    assert column_ids(client, "member=me") == {PRIVATE_COL}
    assert column_ids(client, "project_id=all") == {PUBLIC_COL, PRIVATE_COL}

    res = client.get(f"/columns/{PRIVATE_COL}")
    assert res.status_code == 200, res.text
    assert res.json()["role"] == "owner" and res.json()["is_private"]
    assert res.json()["geometry"]["type"] == "Point"
    assert res.headers["cache-control"] == "private"

    units = client.get(f"/columns/{PRIVATE_COL}/units").json()
    assert [u["unit_name"] for u in units] == ["Secret Formation"]

    mine = client.get("/projects?member=me").json()
    assert [p["project_id"] for p in mine] == [project_id]
    assert mine[0]["t_cols"] == 1


def test_anonymous_and_strangers_see_public_rows_only(client, project_id):
    for token in (None, BOB):
        as_user(token)
        assert column_ids(client, "project_id=all") == {PUBLIC_COL}
        assert column_ids(client, f"col_id={PRIVATE_COL}") == set()
        assert client.get(f"/columns/{PRIVATE_COL}").status_code == 404
        assert client.get(f"/columns/{PRIVATE_COL}/units").status_code == 404
        assert client.get(f"/columns/{PUBLIC_COL}").status_code == 200
        ids = [p["project_id"] for p in client.get("/projects").json()]
        assert ids == [1]


def test_a_stranger_cannot_write(client, project_id):
    as_user(BOB)
    assert client.delete(f"/columns/{PRIVATE_COL}").status_code == 404
    assert client.patch(f"/projects/{project_id}", json={}).status_code == 404
    assert client.delete(f"/projects/{project_id}").status_code == 404
    assert client.get(f"/projects/{project_id}/members").status_code == 404
    # A public project exists for them, but is not theirs to change
    assert client.patch("/projects/1", json={"descrip": "x"}).status_code == 403


def test_policies_reach_child_tables(database, project_id):
    url = database.sync.engine.url.render_as_string(hide_password=False)
    asyncio.run(check_policies(url))


async def check_policies(url):
    counts = (
        "SELECT (SELECT count(*) FROM macrostrat.units),"
        " (SELECT count(*) FROM macrostrat.col_groups)"
    )
    # One connection, so each transaction follows the last on it
    database = AppDatabase(url)
    try:
        async with database.as_caller(ALICE.sub, ALICE.role) as conn:
            assert tuple((await conn.execute(text(counts))).one()) == (1, 2)
        # The pooled connection keeps nothing of the caller before it
        async with database.as_caller() as conn:
            assert tuple((await conn.execute(text(counts))).one()) == (0, 1)
        # A forged claim gains nothing without the member's role
        async with database.as_caller() as conn:
            await conn.execute(
                text("SELECT set_config('request.jwt.claims', :claims, true)"),
                {"claims": '{"sub": "0000-0000-0000-0001"}'},
            )
            assert tuple((await conn.execute(text(counts))).one()) == (0, 1)
    finally:
        await database.dispose()


def test_members(client, project_id):
    as_user(ALICE)
    url = f"/projects/{project_id}/members"
    # The only owner stays an owner, and stays a member
    assert client.put(f"{url}/1", json={"role": "viewer"}).status_code == 409
    assert client.delete(f"{url}/1").status_code == 409
    assert client.put(f"{url}/99", json={"role": "viewer"}).status_code == 404

    res = client.put(f"{url}/2", json={"role": "viewer"})
    assert res.status_code == 200, res.text
    assert [m["name"] for m in client.get(url).json()] == ["Alice", "Bob"]

    as_user(BOB)
    assert column_ids(client, "member=me") == {PRIVATE_COL}
    assert client.get(f"/columns/{PRIVATE_COL}").json()["role"] == "viewer"
    assert client.delete(f"/columns/{PRIVATE_COL}").status_code == 403

    as_user(ALICE)
    assert client.delete(f"{url}/2").status_code == 200
    as_user(BOB)
    assert client.get(f"/columns/{PRIVATE_COL}").status_code == 404


def test_geojson(client, project_id):
    as_user(None)
    res = client.get("/columns?project_id=all&format=geojson")
    data = res.json()["success"]["data"]
    assert data["type"] == "FeatureCollection"
    assert [f["properties"]["col_id"] for f in data["features"]] == [PUBLIC_COL]
    assert data["features"][0]["geometry"]["coordinates"] == [5, 5]


def test_publishing(client, project_id):
    as_user(ALICE)
    res = client.patch(f"/projects/{project_id}", json={"is_private": True})
    assert res.status_code == 422
    res = client.patch(f"/projects/{project_id}", json={"is_private": False})
    assert res.status_code == 200 and not res.json()["is_private"]

    as_user(None)
    assert column_ids(client, "project_id=all") == {PUBLIC_COL, PRIVATE_COL}

    as_user(ALICE)
    assert client.delete(f"/projects/{project_id}").status_code == 409
    assert client.delete(f"/columns/{PRIVATE_COL}").status_code == 200
    assert column_ids(client, "project_id=all") == {PUBLIC_COL}
