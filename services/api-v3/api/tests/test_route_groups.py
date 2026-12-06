"""Route groups: path classification, the guard, and agreement with the gateway."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.route_groups import (
    RASTER_PATH,
    TILE_PATH,
    RouteGroup,
    RouteGroupGuard,
    route_group,
    selected_route_groups,
)

ROUTES_CADDY = (
    Path(__file__).parents[3] / "api-gateway" / "config" / "caddy" / "routes.caddy"
)


@pytest.mark.parametrize(
    "path, group",
    [
        ("/carto/3/2/1", RouteGroup.tiles),
        ("/carto-slim/3/2/1.mvt", RouteGroup.tiles),
        ("/map/sgmc/3/2/1", RouteGroup.tiles),
        ("/map/carto/tilejson.json", RouteGroup.tiles),
        ("/ingestion/bounds/3/2/1", RouteGroup.tiles),
        ("/dev/topology/faces/12/3/4", RouteGroup.tiles),
        ("/stats/web/sgmc/3/2/1", RouteGroup.tiles),
        ("/rasters/layer/relief/tiles/WebMercatorQuad/3/2/1@2x.png", RouteGroup.raster),
        ("/rasters/layer/relief/WebMercatorQuad/tilejson.json", RouteGroup.raster),
        ("/cog/info", RouteGroup.raster),
        ("/elevation/point/1,2", RouteGroup.raster),
        ("/columns", RouteGroup.api),
        ("/regions/1", RouteGroup.api),
        ("/dev/topology/info", RouteGroup.api),
        ("/tasks/x/recent/1", RouteGroup.api),
        ("/carto/3/2", RouteGroup.api),
        ("/cogs", RouteGroup.api),
    ],
)
def test_route_group(path, group):
    assert route_group(path) == group


def test_gateway_uses_the_same_patterns():
    caddyfile = ROUTES_CADDY.read_text()
    patterns = re.findall(r"^\s*(?:@v3_\w+ |not )?path_regexp (\S+)$", caddyfile, re.M)
    assert patterns == [RASTER_PATH.pattern, RASTER_PATH.pattern, TILE_PATH.pattern]


def test_selected_route_groups():
    assert selected_route_groups("") == frozenset(RouteGroup)
    assert selected_route_groups("tiles") == {RouteGroup.tiles}
    assert selected_route_groups(" api, raster ") == {RouteGroup.api, RouteGroup.raster}
    with pytest.raises(ValueError):
        selected_route_groups("vector")


def _client(*groups):
    app = FastAPI()
    for path in ("/carto/{z}/{x}/{y}", "/columns", "/cog/info", "/health"):
        app.add_api_route(path, lambda: {"ok": True})
    app.add_middleware(RouteGroupGuard, groups=groups)
    return TestClient(app)


def test_guard_answers_its_groups():
    client = _client(RouteGroup.tiles)
    assert client.get("/carto/3/2/1").status_code == 200
    assert client.get("/health").status_code == 200


def test_guard_refuses_other_groups():
    client = _client(RouteGroup.tiles)
    for path in ("/columns", "/cog/info"):
        res = client.get(path)
        assert res.status_code == 421
        assert "does not answer" in res.text
