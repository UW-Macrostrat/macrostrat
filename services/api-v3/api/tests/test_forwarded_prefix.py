"""`X-Forwarded-Prefix` reaches absolute URLs and leaves routing alone."""

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from pytest import mark

from api.forwarded_prefix import ForwardedPrefix

app = FastAPI(root_path_in_servers=False)


@app.get("/carto/tilejson.json")
def tilejson(request: Request):
    return {
        "base": str(request.base_url),
        "tiles": request.url_for("tile", z=1, x=2, y=3).path,
    }


@app.get("/carto/{z}/{x}/{y}", name="tile")
def tile(z: int, x: int, y: int):
    return {}


# A route that starts with a prefix the gateway sends locally.
@app.get("/tiles/info")
def tiles_info():
    return {"ok": True}


app.add_middleware(ForwardedPrefix)
client = TestClient(app, base_url="https://macrostrat.org")


def fetch(path, prefix=None):
    headers = {} if prefix is None else {"X-Forwarded-Prefix": prefix}
    res = client.get(path, headers=headers)
    assert res.status_code == 200
    return res.json()


def test_prefix_enters_absolute_urls():
    body = fetch("/carto/tilejson.json", "/api/v3")
    assert body["base"] == "https://macrostrat.org/api/v3/"
    assert body["tiles"] == "/api/v3/carto/1/2/3"


def test_no_prefix_serves_at_the_root():
    assert fetch("/carto/tilejson.json")["base"] == "https://macrostrat.org/"


@mark.parametrize("prefix", ["", "/", "https://evil.example", "//evil.example", "/a b"])
def test_invalid_prefixes_are_ignored(prefix):
    assert fetch("/carto/tilejson.json", prefix)["base"] == "https://macrostrat.org/"


def test_a_route_starting_with_the_prefix_still_routes():
    assert fetch("/tiles/info", "/tiles") == {"ok": True}


def test_the_spec_names_no_prefix():
    spec = client.get("/openapi.json", headers={"X-Forwarded-Prefix": "/api/v3"})
    assert "servers" not in spec.json()
