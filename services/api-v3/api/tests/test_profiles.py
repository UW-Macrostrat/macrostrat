"""Profiles: path classification, the guard, and agreement with the gateway."""

import re
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.profiles import (
    RASTER_PATH,
    TILE_PATH,
    Profile,
    ProfileGuard,
    active_profiles,
    profile_for,
)

ROUTES_CADDY = (
    Path(__file__).parents[3] / "api-gateway" / "config" / "caddy" / "routes.caddy"
)


@pytest.mark.parametrize(
    "path, profile",
    [
        ("/carto/3/2/1", Profile.tiles),
        ("/carto-slim/3/2/1.mvt", Profile.tiles),
        ("/map/sgmc/3/2/1", Profile.tiles),
        ("/map/carto/tilejson.json", Profile.tiles),
        ("/ingestion/bounds/3/2/1", Profile.tiles),
        ("/dev/topology/faces/12/3/4", Profile.tiles),
        ("/stats/web/sgmc/3/2/1", Profile.tiles),
        ("/rasters/layer/relief/tiles/WebMercatorQuad/3/2/1@2x.png", Profile.raster),
        ("/rasters/layer/relief/WebMercatorQuad/tilejson.json", Profile.raster),
        ("/cog/info", Profile.raster),
        ("/surfaces/global-topography/profile", Profile.raster),
        ("/columns", Profile.api),
        ("/regions/1", Profile.api),
        ("/dev/topology/info", Profile.api),
        ("/tasks/x/recent/1", Profile.api),
        ("/carto/3/2", Profile.api),
        ("/cogs", Profile.api),
    ],
)
def test_profile_for(path, profile):
    assert profile_for(path) == profile


def test_gateway_uses_the_same_patterns():
    caddyfile = ROUTES_CADDY.read_text()
    patterns = re.findall(r"^\s*(?:@v3_\w+ |not )?path_regexp (\S+)$", caddyfile, re.M)
    assert patterns == [RASTER_PATH.pattern, RASTER_PATH.pattern, TILE_PATH.pattern]


def test_active_profiles():
    assert active_profiles("") == frozenset(Profile)
    assert active_profiles("tiles") == {Profile.tiles}
    assert active_profiles(" api, raster ") == {Profile.api, Profile.raster}
    with pytest.raises(ValueError):
        active_profiles("vector")


def _client(*profiles):
    app = FastAPI()
    for path in ("/carto/{z}/{x}/{y}", "/columns", "/cog/info", "/health"):
        app.add_api_route(path, lambda: {"ok": True})
    app.add_middleware(ProfileGuard, profiles=profiles)
    return TestClient(app)


def test_guard_answers_its_profiles():
    client = _client(Profile.tiles)
    assert client.get("/carto/3/2/1").status_code == 200
    assert client.get("/health").status_code == 200


def test_guard_refuses_other_profiles():
    client = _client(Profile.tiles)
    for path in ("/columns", "/cog/info"):
        res = client.get(path)
        assert res.status_code == 421
        assert "does not answer" in res.text
