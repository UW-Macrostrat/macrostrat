"""The elevation service, end to end against tiny generated rasters.

Two layers in the shape of the real arrangement: a fine int16 land tile whose
sea is stored as 0 (SRTM GL1) over a coarse float32 global layer with NaN
nodata. What is asserted is which raster answers and that water
falls through — the sampling arithmetic itself is tested in
`macrostrat.raster_layers`.
"""

import math

import pytest
from fastapi.routing import iter_route_contexts

pytest.importorskip("macrostrat.raster_layers.sampling")

# Nothing from `api.tiles` is imported at module level: importing
# any of its subpackages builds the whole app, and that must not happen before
# the `app` fixture has pointed `DATABASE_URL` at the test database.

# The two layer slugs the service composites, finest first — mirrored from
# `api.tiles.elevation.ELEVATION_LAYERS` and asserted equal below.
ELEVATION_LAYERS = ["cop30", "srtm-gl1", "gebco-2023"]
# The fixtures fill the finest and the global layer, leaving one between empty.
LAND_LAYER, GLOBAL_LAYER = ELEVATION_LAYERS[0], ELEVATION_LAYERS[-1]

FINE_BOUNDS = (-105.0, 40.0, -104.9, 40.1)
FINE_OCEAN = (-105.0, 40.0, -104.97, 40.1)
COARSE_BOUNDS = (-105.5, 39.5, -104.5, 40.5)

LAND = (-104.92, 40.05)
SEA = (-104.99, 40.05)
NOWHERE = (10.0, 10.0)
# Under the coarse layer alone.
OPEN_SEA = (-105.3, 40.05)


@pytest.fixture(scope="module")
def elevation_app(app, test_database_url):
    """The app with the elevation routes mounted against the test database.

    They mount at import when `DATABASE_URL` is set; when the package was
    imported earlier (another test module at collection time) they are added
    here, against the same database the fixtures fill.
    """
    from api.tiles.elevation import ELEVATION_LAYERS as declared
    from api.tiles.elevation import (
        TOPOGRAPHY_PREFIX,
        register_elevation_routes,
    )

    assert declared == ELEVATION_LAYERS
    mounted = any(
        getattr(r, "path", "").startswith(TOPOGRAPHY_PREFIX + "/")
        for r in iter_route_contexts(app.routes)
    )
    if not mounted:
        assert register_elevation_routes(app, database_url=test_database_url)
    return app


@pytest.fixture(scope="module")
def elevation_data(db, tmp_path_factory):
    """Register the two test layers under the slugs the service composites."""
    from macrostrat.raster_index import RasterIndex
    from macrostrat.raster_index.testing import create_test_dem

    directory = tmp_path_factory.mktemp("dems")
    fine = create_test_dem(
        directory / "fine.tif",
        FINE_BOUNDS,
        size=128,
        dtype="int16",
        nodata=-32768,
        base=1000,
        ocean=FINE_OCEAN,
        ocean_value=0,
    )
    coarse = create_test_dem(
        directory / "coarse.tif",
        COARSE_BOUNDS,
        size=64,
        dtype="float32",
        nodata=math.nan,
        base=-4000,
        step=10,
    )
    index = RasterIndex(db.engine)
    if not index.schema_exists():
        index.create_schema()
    land, global_ = LAND_LAYER, GLOBAL_LAYER
    index.register_layer(land, name="Fine land tiles")
    index.register_layer(global_, name="Coarse global layer")
    index.add_raster(fine, layer=land, slug="fine")
    index.add_raster(coarse, layer=global_, slug="coarse")
    index.set_nodata(land, 0)
    return index


class TestMounting:
    def test_routes_are_registered(self, elevation_app):
        paths = {
            getattr(r, "path", "") for r in iter_route_contexts(elevation_app.routes)
        }
        assert "/surfaces/global-topography/point/{lng},{lat}" in paths
        assert "/surfaces/global-topography/profile" in paths

    def test_routes_are_public(self, client, elevation_app, elevation_data):
        """Public data, public route — unlike the `/rasters/*` mosaics."""
        response = client.get("/surfaces/global-topography/point/{},{}".format(*LAND))
        assert response.status_code == 200


class TestLayerTiles:
    """The by-name mosaic route, over the test layer's one fine raster."""

    BASE = f"/rasters/layer/{LAND_LAYER}"

    @pytest.fixture(scope="class")
    def layer_client(self, elevation_data):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.tiles.rasters import NAMED_LAYER_PREFIX, _named_layer_router

        app = FastAPI()
        app.include_router(
            _named_layer_router(elevation_data, NAMED_LAYER_PREFIX),
            prefix=NAMED_LAYER_PREFIX,
        )
        return TestClient(app)

    @pytest.fixture(scope="class")
    def zooms(self, layer_client):
        tilejson = layer_client.get(f"{self.BASE}/WebMercatorQuad/tilejson.json")
        return tilejson.json()["minzoom"], tilejson.json()["maxzoom"]

    def tile_path(self, z):
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(*LAND, z)
        return f"{self.BASE}/tiles/WebMercatorQuad/{z}/{t.x}/{t.y}"

    def test_the_app_keeps_scale_suffixes(self, client, elevation_app, zooms):
        """titiler 2 dropped `@2x`; the app's middleware maps it to `tilesize`."""
        import os
        import time

        import jwt
        from rasterio.io import MemoryFile

        claims = {"aud": "tileserver", "scope": "tiles:map", "exp": time.time() + 60}
        token = jwt.encode(claims, os.environ["SECRET_KEY"], algorithm="HS256")
        headers = {"Authorization": f"Bearer {token}"}
        path = self.tile_path(zooms[1])
        scaled = client.get(path + "@2x.png", headers=headers)
        sized = client.get(path + ".png?tilesize=512", headers=headers)
        assert scaled.status_code == 200
        assert scaled.content == sized.content
        with MemoryFile(scaled.content) as memfile, memfile.open() as image:
            assert (image.width, image.height) == (512, 512)

    def test_a_tile_counts_the_files_it_read(self, layer_client, zooms):
        """`X-Asset-Count` is how a multi-file layer's tile cost is seen."""
        response = layer_client.get(self.tile_path(zooms[1]) + ".png")
        assert response.status_code == 200
        assert response.headers["x-asset-count"] == "1"
        assert "x-assets" not in response.headers
        listed = layer_client.get(self.tile_path(zooms[1]) + "/assets").json()
        assert [h.rsplit("/", 1)[-1] for h in listed] == ["fine.tif"]

    def test_contours_are_a_vector_tile(self, layer_client, zooms):
        import mapbox_vector_tile

        minzoom, maxzoom = zooms
        response = layer_client.get(
            self.tile_path(maxzoom).replace("/tiles/WebMercatorQuad/", "/contours/"),
            params={"interval": 1},
        )
        assert response.status_code == 200
        assert response.headers["x-asset-count"] == "1"
        lines = mapbox_vector_tile.decode(response.content)["contours"]["features"]
        assert lines and all(f["properties"]["ele"] % 1 == 0 for f in lines)
        below = self.tile_path(minzoom - 1).replace(
            "/tiles/WebMercatorQuad/", "/contours/"
        )
        assert layer_client.get(below).status_code == 404

    def test_summary_counts_without_footprints(self, layer_client):
        whole = layer_client.get(f"{self.BASE}/summary").json()
        assert whole["rasters"] == 1
        west, south, east, north = whole["bounds"]
        assert west <= LAND[0] <= east and south <= LAND[1] <= north
        none = layer_client.get(f"{self.BASE}/summary?datasets=nope").json()
        assert none == {"rasters": 0, "bounds": None}

    def test_tiles_outside_the_advertised_zooms_are_404(self, layer_client, zooms):
        minzoom, maxzoom = zooms
        for z in (minzoom, maxzoom):
            assert layer_client.get(self.tile_path(z) + ".png").status_code == 200
        below = layer_client.get(self.tile_path(minzoom - 1) + ".png")
        assert below.status_code == 404
        assert f"z{minzoom}" in below.json()["detail"]
        above = layer_client.get(self.tile_path(maxzoom + 1) + ".png")
        assert above.status_code == 404

    def test_tile_info_reports_scale_and_floor(self, layer_client, zooms):
        def info(z):
            response = layer_client.get(self.tile_path(z) + "/info")
            assert response.status_code == 200
            return response.json()

        native = info(zooms[1])
        fine = native["assets"][0]
        assert fine["slug"] == "fine"
        assert fine["floor"] == fine["minzoom"] - 3
        assert native["selection"]["rendered"]

        past = info(fine["maxzoom"] + 2)
        assert past["assets"][0]["scale"] == "overzoomed"
        assert past["assets"][0]["excess"] == 0.25
        assert not past["selection"]["rendered"]

        coarse = info(0)
        assert coarse["selection"]["asset_count"] == 0
        assert coarse["selection"]["below_floor"] == 1
        assert not coarse["selection"]["rendered"]


class TestNativeTiles:
    """The composite's tiles are 404s where every raster is past its own zoom."""

    BASE = "/rasters/layer/global-topography"

    @pytest.fixture(scope="class")
    def composite_client(self, elevation_data):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.tiles.rasters import _layer_router, raster_layer_configs

        config = next(
            c for c in raster_layer_configs() if c.slug == "global-topography"
        )
        app = FastAPI()
        app.include_router(
            _layer_router(config, elevation_data, self.BASE), prefix=self.BASE
        )
        return TestClient(app)

    def path(self, kind, z, lng, lat):
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(lng, lat, z)
        if kind == "contours":
            return f"{self.BASE}/contours/{z}/{t.x}/{t.y}?interval=500"
        return f"{self.BASE}/tiles/WebMercatorQuad/{z}/{t.x}/{t.y}.npy"

    def test_overscaled_sea_is_a_404(self, composite_client, elevation_data):
        z = elevation_data.layer_extent([LAND_LAYER]).maxzoom
        assert z > elevation_data.layer_extent([GLOBAL_LAYER]).maxzoom
        get = composite_client.get
        assert get(self.path("tiles", z, *OPEN_SEA)).status_code == 404
        assert get(self.path("tiles", z, *LAND)).status_code == 200
        assert get(self.path("contours", z, *OPEN_SEA)).status_code == 200

    def test_native_sea_is_drawn(self, composite_client, elevation_data):
        z = elevation_data.layer_extent([GLOBAL_LAYER]).maxzoom
        response = composite_client.get(self.path("tiles", z, *OPEN_SEA))
        assert response.status_code == 200, response.text


class TestPoint:
    def test_land(self, client, elevation_app, elevation_data):
        data = client.get(
            "/surfaces/global-topography/point/{},{}".format(*LAND)
        ).json()
        assert 1000 <= data["elevation"] <= 1127
        assert data["source"]["layer"] == LAND_LAYER
        assert data["source"]["raster"] == "fine"
        assert data["source"]["resolution"] > 0

    def test_sea_falls_through_to_bathymetry(
        self, client, elevation_app, elevation_data
    ):
        response = client.get("/surfaces/global-topography/point/{},{}".format(*SEA))
        data = response.json()
        assert data["elevation"] < 0
        assert data["source"]["layer"] == GLOBAL_LAYER
        assert response.headers["x-asset-count"] == "1"

    def test_nothing_there_is_null_not_an_error(
        self, client, elevation_app, elevation_data
    ):
        response = client.get(
            "/surfaces/global-topography/point/{},{}".format(*NOWHERE)
        )
        assert response.status_code == 200
        data = response.json()
        assert data["elevation"] is None
        assert data["source"] is None

    def test_the_index_answers_once_it_holds_a_layer(
        self, client, elevation_app, elevation_data
    ):
        data = client.get(
            "/surfaces/global-topography/point/{},{}".format(*LAND)
        ).json()
        assert data["backend"] == "cog"

    def test_a_coarse_resolution_reads_the_coarse_product(
        self, client, elevation_app, elevation_data
    ):
        data = client.get(
            "/surfaces/global-topography/point/{},{}".format(*LAND),
            # z6 at 40°: the coarse raster's own scale, as native reads require.
            params={"resolution": 2000},
        ).json()
        assert data["source"]["raster"] == "coarse"

    def test_out_of_range_coordinates(self, client, elevation_app):
        assert client.get("/surfaces/global-topography/point/200,40").status_code == 422


class TestProfile:
    def test_profiles_are_read_at_their_spacing(self, elevation_app):
        """Only points take `?resolution=`: a finer read than the spacing gains nothing."""
        paths = elevation_app.openapi()["paths"]
        profile = paths["/surfaces/global-topography/profile"]["get"]
        point = paths["/surfaces/global-topography/point/{lng},{lat}"]["get"]
        assert "resolution" not in {p["name"] for p in profile["parameters"]}
        assert "resolution" in {p["name"] for p in point["parameters"]}

    def test_across_the_coast(self, client, elevation_app, elevation_data):
        response = client.get(
            "/surfaces/global-topography/profile",
            params=dict(
                start_lng=-104.995, start_lat=40.05, end_lng=-104.905, end_lat=40.05
            ),
        )
        assert response.status_code == 200
        data = response.json()
        assert len(data["samples"]) == 201
        assert data["samples"][0]["distance"] == 0
        assert data["samples"][-1]["distance"] == data["length"]
        assert all(s["elevation"] is not None for s in data["samples"])
        assert data["samples"][0]["source"]["raster"] == "coarse"
        assert data["samples"][-1]["source"]["raster"] == "fine"
        assert {s["layer"] for s in data["sources"]} == {LAND_LAYER, GLOBAL_LAYER}
        assert response.headers["x-asset-count"] == "2"

    def test_order_is_preserved(self, client, elevation_app, elevation_data):
        """East to west stays east to west; the legacy API reorders, this does not."""
        data = client.get(
            "/surfaces/global-topography/profile",
            params=dict(
                start_lng=-104.905,
                start_lat=40.05,
                end_lng=-104.995,
                end_lat=40.05,
                samples=5,
            ),
        ).json()
        assert data["samples"][0]["lng"] == -104.905

    def test_sample_count_is_bounded(self, client, elevation_app):
        params = dict(start_lng=0, start_lat=0, end_lng=1, end_lat=1)
        assert (
            client.get(
                "/surfaces/global-topography/profile", params={**params, "samples": 1}
            ).status_code
            == 422
        )
        assert (
            client.get(
                "/surfaces/global-topography/profile",
                params={**params, "samples": 5000},
            ).status_code
            == 422
        )

    def test_a_coarse_profile_only_opens_the_coarse_product(
        self, client, elevation_app, elevation_data
    ):
        data = client.get(
            "/surfaces/global-topography/profile",
            params=dict(
                start_lng=-105.45,
                start_lat=39.55,
                end_lng=-104.55,
                end_lat=40.45,
                # ~2.2 km spacing: z6, the coarse raster's own scale.
                samples=60,
            ),
        ).json()
        assert [s["raster"] for s in data["sources"]] == ["coarse"]


class TestLegacyBackend:
    """The legacy Postgres queries behind the same routes, and the choice between them.

    The service can serve today's answers in an environment with no COG layer
    registered, so the legacy API can move to it first and each environment
    migrate by registering layers. Tiny PostGIS rasters stand in for
    `sources.srtm1` / `sources.etopo1`.
    """

    @pytest.fixture(scope="class")
    def legacy_tables(self, db):
        from sqlalchemy import text

        with db.engine.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS postgis_raster"))
            conn.execute(text("CREATE SCHEMA IF NOT EXISTS sources"))
            # A 10×10 "SRTM" tile of 500 m at 0.01° over 20–20.1°E, 49.9–50°N,
            # and a coarse "etopo1" of -3000 m over 19–21°E, 49–51°N.
            conn.execute(
                text(
                    "CREATE TABLE sources.srtm1 AS SELECT ST_AddBand("
                    "ST_MakeEmptyRaster(10, 10, 20.0, 50.0, 0.01, -0.01, 0, 0, 4326),"
                    " '16BSI'::text, 500, -32767) AS rast"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE sources.etopo1 AS SELECT ST_AddBand("
                    "ST_MakeEmptyRaster(20, 20, 19.0, 51.0, 0.1, -0.1, 0, 0, 4326),"
                    " '16BSI'::text, -3000, NULL) AS rast"
                )
            )
        yield
        with db.engine.begin() as conn:
            conn.execute(text("DROP TABLE sources.srtm1"))
            conn.execute(text("DROP TABLE sources.etopo1"))

    @pytest.fixture(scope="class")
    def legacy_client(self, legacy_tables, test_database_url, elevation_data):
        """A fresh app with both backends, so selection can be tested in isolation."""
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.tiles.elevation import build_elevation_router
        from api.tiles.elevation.legacy import LegacyElevation
        from macrostrat.raster_index import RasterIndex

        app = FastAPI()
        app.include_router(
            build_elevation_router(
                RasterIndex(test_database_url), LegacyElevation(test_database_url)
            ),
            prefix="/elevation",
        )
        return TestClient(app)

    def test_point_from_srtm(self, legacy_client):
        data = legacy_client.get("/elevation/point/20.05,49.95?backend=legacy").json()
        assert data["backend"] == "legacy"
        assert data["elevation"] == 500
        assert data["source"] == {
            "layer": "legacy",
            "raster": "srtm1",
            "resolution": 30.0,
        }

    def test_point_falls_through_to_etopo(self, legacy_client):
        data = legacy_client.get("/elevation/point/20.5,49.5?backend=legacy").json()
        assert data["elevation"] == -3000
        assert data["source"]["raster"] == "etopo1"

    def test_point_outside_everything(self, legacy_client):
        data = legacy_client.get("/elevation/point/0,0?backend=legacy").json()
        assert data["elevation"] is None and data["source"] is None

    def test_profile(self, legacy_client):
        data = legacy_client.get(
            "/elevation/profile",
            params=dict(
                start_lng=20.05,
                start_lat=49.95,
                end_lng=20.5,
                end_lat=49.95,
                samples=5,
                backend="legacy",
            ),
        ).json()
        assert data["backend"] == "legacy"
        assert [s["elevation"] for s in data["samples"]] == [
            500,
            -3000,
            -3000,
            -3000,
            -3000,
        ]
        assert data["samples"][0]["distance"] == 0
        assert data["samples"][-1]["distance"] == data["length"] > 30000
        assert [s["raster"] for s in data["sources"]] == ["srtm1", "etopo1"]

    def test_the_index_wins_by_default_once_it_has_layers(self, legacy_client):
        data = legacy_client.get("/elevation/point/{},{}".format(*LAND)).json()
        assert data["backend"] == "cog"

    def test_forcing_cog(self, legacy_client):
        data = legacy_client.get("/elevation/point/20.05,49.95?backend=cog").json()
        assert data["backend"] == "cog" and data["elevation"] is None

    def test_unconfigured_backend_is_a_503(self, test_database_url):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.tiles.elevation import build_elevation_router
        from api.tiles.elevation.legacy import LegacyElevation

        app = FastAPI()
        app.include_router(
            build_elevation_router(None, LegacyElevation(test_database_url)),
            prefix="/elevation",
        )
        client = TestClient(app)
        assert client.get("/elevation/point/1,1?backend=cog").status_code == 503
        assert client.get("/elevation/point/1,1").json()["backend"] == "legacy"


class TestSelection:
    """`ElevationBackends.choose`, without a database."""

    class FakeLayer:
        def __init__(self, slug):
            self.slug = slug

    class FakeIndex:
        def __init__(self, slugs):
            self.slugs = slugs
            self.calls = 0

        def layers(self):
            self.calls += 1
            return [TestSelection.FakeLayer(s) for s in self.slugs]

    def test_legacy_until_the_index_has_a_layer(self):
        from api.tiles.elevation import ElevationBackends

        backends = ElevationBackends(self.FakeIndex(["emit-minerals"]), legacy=object())
        assert backends.choose(None) == "legacy"
        backends = ElevationBackends(self.FakeIndex(["gebco-2023"]), legacy=object())
        assert backends.choose(None) == "cog"

    def test_readiness_is_remembered(self):
        from api.tiles.elevation import ElevationBackends

        index = self.FakeIndex(["srtm-gl1"])
        backends = ElevationBackends(index, legacy=object())
        for _ in range(5):
            backends.choose(None)
        assert index.calls == 1

    def test_an_index_without_elevation_layers_is_a_503(self):
        from fastapi import HTTPException

        from api.tiles.elevation import ElevationBackends

        backends = ElevationBackends(self.FakeIndex(["emit-minerals"]), legacy=None)
        for requested in (None, "cog"):
            with pytest.raises(HTTPException) as err:
                backends.choose(requested)
            assert err.value.status_code == 503
            assert "cop30" in err.value.detail


def test_contour_levels_on_a_ramp():
    """Lines fall at each interval across a ramp, with every fifth an index line."""
    import mapbox_vector_tile
    import numpy as np

    from api.tiles.rasters.contours import BUFFER, TILE, contour_tile

    size = TILE + 2 * BUFFER
    ramp = np.ma.masked_array(np.tile(np.linspace(0, 1000, size), (size, 1)))
    lines = mapbox_vector_tile.decode(contour_tile(ramp, 100))["contours"]["features"]
    levels = {f["properties"]["ele"]: f["properties"]["index"] for f in lines}
    assert set(range(100, 1000, 100)) <= set(levels)
    assert levels[500] and not levels[300]


def mapterhorn_stand_in(*, fail=False):
    """Mapterhorn with tiles to z14: sea as 0 west of `FINE_OCEAN`, else 1500 m."""
    import numpy

    from api.tiles.elevation.mapterhorn import (
        MapterhornElevation,
        MapterhornUnavailable,
    )

    class StandIn(MapterhornElevation):
        def _fetch(self, z, x, y):
            if fail:
                raise MapterhornUnavailable("Mapterhorn answered 503")
            if z > 14:
                return None
            columns = (x + (numpy.arange(512) + 0.5) / 512) / 2**z * 360 - 180
            row = numpy.where(columns <= FINE_OCEAN[2], 0, 1500)
            return numpy.tile(row, (512, 1)).astype("float32")

    return StandIn()


def mapterhorn_app(test_database_url, *, fail=False):
    """The routes over the stand-in."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.tiles.elevation import build_elevation_router
    from macrostrat.raster_index import RasterIndex

    app = FastAPI()
    app.include_router(
        build_elevation_router(
            RasterIndex(test_database_url), mapterhorn=mapterhorn_stand_in(fail=fail)
        ),
        prefix="/elevation",
    )
    return TestClient(app)


class TestMapterhorn:
    @pytest.fixture(scope="class")
    def mapterhorn_client(self, test_database_url, elevation_data):
        return mapterhorn_app(test_database_url)

    def test_land_from_the_deepest_tile(self, mapterhorn_client):
        url = "/elevation/point/{},{}?backend=mapterhorn".format(*LAND)
        data = mapterhorn_client.get(url).json()
        assert data["backend"] == "mapterhorn"
        assert data["elevation"] == 1500
        assert data["source"]["layer"] == "mapterhorn"
        assert data["source"]["raster"] == "z14"

    def test_sea_falls_back_to_gebco(self, mapterhorn_client):
        url = "/elevation/point/{},{}?backend=mapterhorn".format(*SEA)
        data = mapterhorn_client.get(url).json()
        assert data["elevation"] < 0
        assert data["source"]["layer"] == GLOBAL_LAYER

    def test_profile_across_the_coast(self, mapterhorn_client):
        data = mapterhorn_client.get(
            "/elevation/profile",
            params=dict(
                start_lng=SEA[0],
                start_lat=SEA[1],
                end_lng=LAND[0],
                end_lat=LAND[1],
                samples=20,
                backend="mapterhorn",
            ),
        ).json()
        first, last = data["samples"][0], data["samples"][-1]
        assert first["source"]["layer"] == GLOBAL_LAYER and first["elevation"] < 0
        assert last["source"]["layer"] == "mapterhorn" and last["elevation"] == 1500
        assert {s["layer"] for s in data["sources"]} == {GLOBAL_LAYER, "mapterhorn"}

    def test_never_chosen_unless_asked(self, mapterhorn_client):
        url = "/elevation/point/{},{}".format(*LAND)
        assert mapterhorn_client.get(url).json()["backend"] == "cog"

    def test_an_upstream_failure_is_a_502(self, test_database_url, elevation_data):
        client = mapterhorn_app(test_database_url, fail=True)
        url = "/elevation/point/{},{}?backend=mapterhorn".format(*LAND)
        assert client.get(url).status_code == 502


class TestMapterhornTiles:
    """Mapterhorn as a tile layer, with GEBCO from the index under the sea."""

    @pytest.fixture(scope="class")
    def tiles_client(self, test_database_url, elevation_data):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from api.tiles.elevation.mapterhorn_tiles import mapterhorn_tile_router
        from macrostrat.raster_index import RasterIndex

        app = FastAPI()
        prefix = "/rasters/mapterhorn"
        app.include_router(
            mapterhorn_tile_router(
                mapterhorn_stand_in(),
                RasterIndex(test_database_url),
                GLOBAL_LAYER,
                prefix,
            ),
            prefix=prefix,
        )
        return TestClient(app)

    def read(self, client, z, lng, lat, **params):
        import io

        import morecantile
        import numpy

        t = morecantile.tms.get("WebMercatorQuad").tile(lng, lat, z)
        path = f"/rasters/mapterhorn/tiles/WebMercatorQuad/{z}/{t.x}/{t.y}.npy"
        response = client.get(path, params=params)
        assert response.status_code == 200, response.text
        data = numpy.load(io.BytesIO(response.content))
        # Band then mask, as titiler's npy encodes a masked image.
        return data[0], data[1] == 0

    def test_sea_is_filled_from_gebco(self, tiles_client):
        """A z12 tile on the coast: land from Mapterhorn, sea from GEBCO."""
        values, masked = self.read(tiles_client, 12, FINE_OCEAN[2], LAND[1])
        assert not masked.any()
        assert (values == 1500).any()
        assert (values < 0).any()

    def test_past_mapterhorn_depth_is_a_404(self, tiles_client):
        """So the map magnifies the parent it holds; the server searches nothing."""
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(*LAND, 16)
        path = f"/rasters/mapterhorn/tiles/WebMercatorQuad/16/{t.x}/{t.y}.npy"
        assert tiles_client.get(path).status_code == 404

    def test_contours_reach_past_mapterhorn_depth(self, tiles_client):
        """A vector tile that 404s is drawn empty, so contours magnify instead."""
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(FINE_OCEAN[2], LAND[1], 16)
        path = f"/rasters/mapterhorn/contours/16/{t.x}/{t.y}?interval=500"
        response = tiles_client.get(path)
        assert response.status_code == 200, response.text
        assert len(response.content) > 0

    def test_open_sea_past_gebco_zoom_is_a_404(self, tiles_client, elevation_data):
        """GEBCO magnified is no better than the parent the map already holds."""
        import morecantile

        tms = morecantile.tms.get("WebMercatorQuad")
        native = elevation_data.layer_extent([GLOBAL_LAYER]).maxzoom
        # z12 is the first wholly west of the stand-in's coast.
        assert native < 12
        for z, status in ((native, 200), (12, 404)):
            t = tms.tile(*OPEN_SEA, z)
            path = f"/rasters/mapterhorn/tiles/WebMercatorQuad/{z}/{t.x}/{t.y}.npy"
            assert tiles_client.get(path).status_code == status, z
        path = f"/rasters/mapterhorn/contours/{z}/{t.x}/{t.y}?interval=500"
        assert tiles_client.get(path).status_code == 200

    def test_tiles_take_titiler_rendering(self, tiles_client):
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(*LAND, 12)
        response = tiles_client.get(
            f"/rasters/mapterhorn/tiles/WebMercatorQuad/12/{t.x}/{t.y}.png",
            params=dict(algorithm="terrainrgb", tilesize=512),
        )
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/png"

    def test_contours_cross_the_coast(self, tiles_client):
        import morecantile

        t = morecantile.tms.get("WebMercatorQuad").tile(FINE_OCEAN[2], LAND[1], 12)
        # Coarse, so the stand-in's 1500 m sea cliff stays under the line limit.
        path = f"/rasters/mapterhorn/contours/12/{t.x}/{t.y}?interval=500"
        response = tiles_client.get(path)
        assert response.status_code == 200, response.text
        assert len(response.content) > 0

    def test_point_and_tilejson(self, tiles_client):
        base = "/rasters/mapterhorn"
        point = tiles_client.get(base + "/point/{},{}".format(*LAND)).json()
        assert point["values"] == [1500]
        tilejson = tiles_client.get(base + "/WebMercatorQuad/tilejson.json").json()
        assert tilejson["maxzoom"] == 18
        assert base + "/tiles/WebMercatorQuad/{z}/{x}/{y}" in tilejson["tiles"][0]


class TestTileCache:
    def cache(self, fetch, **kwargs):
        from api.tiles.elevation.mapterhorn import TileCache

        return TileCache(fetch, **{"maxsize": 2, "ttl": 60, **kwargs})

    def test_concurrent_requests_share_one_fetch(self):
        import time
        from concurrent.futures import ThreadPoolExecutor

        calls = []

        def fetch(z, x, y):
            calls.append((z, x, y))
            time.sleep(0.1)
            return b"tile"

        cache = self.cache(fetch)
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: cache.get((1, 2, 3)), range(4)))
        assert results == [b"tile"] * 4
        assert calls == [(1, 2, 3)]

    def test_entries_expire_and_the_oldest_is_evicted(self):
        now = [0.0]
        calls = []

        def fetch(*key):
            calls.append(key)
            return key

        cache = self.cache(fetch, clock=lambda: now[0])
        for key in [(0, 0, 0), (1, 0, 0), (0, 0, 0)]:
            cache.get(key)
        assert len(calls) == 2
        cache.get((2, 0, 0))  # evicts (1, 0, 0), the least recently used
        cache.get((1, 0, 0))
        assert len(calls) == 4
        now[0] = 61.0
        cache.get((1, 0, 0))
        assert len(calls) == 5

    def test_failures_are_not_kept(self):
        from api.tiles.elevation.mapterhorn import MapterhornUnavailable

        outcomes = [MapterhornUnavailable("503"), b"tile"]

        def fetch(*key):
            outcome = outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        cache = self.cache(fetch)
        with pytest.raises(MapterhornUnavailable):
            cache.get((0, 0, 0))
        assert cache.get((0, 0, 0)) == b"tile"
