"""
Simple tests for the Macrostrat system.
If these tests pass, the external-facing Macrostrat system is likely
functioning correctly.

Unlike unit or integration tests, these tests depend on the state
of the deployed system and can depend on specific data being present.
As such, they may need to evolve with Macrostrat's data holdings.
"""

from time import sleep
from uuid import uuid4

from pytest import mark
from requests import Session

client = Session()


def unique(url):
    """A fresh URL, so no earlier request's cached response answers it."""
    sep = "&" if "?" in url else "?"
    return f"{url}{sep}n={uuid4().hex}"


# Exponential backoff for up to 20 seconds
def exponential_backoff(url):
    for i in range(5):
        res = client.get(url)
        if res.status_code == 200:
            yield res
        sleep(2**i)
    yield res


def test_tile_cache(tiles_url):
    url = tiles_url + "/carto-slim/3/1/2"

    for res in exponential_backoff(url):
        if res.headers.get("x-cache") == "hit":
            return
    assert False, "Tile cache did not work"


def test_web_unknown_page(web_url):
    res = client.get(web_url + "/this-is-a-404")
    assert res.status_code == 404


valid_urls = ["/", "/api/v2", "/api/columns", "/columns", "/projects", "/docs", "/map"]


@mark.parametrize("url", valid_urls)
def test_web_pages(base_url, web_url, url):
    res = client.get(base_url + url)
    if base_url != web_url and res.status_code != 200:
        res = client.get(web_url + url)
    assert res.status_code == 200


# API v2's carto PNGs, an address older clients still use
def test_legacy_tile(base_url):
    url = base_url + "/api/v2/maps/burwell/emphasized/1/0/1/tile.png"
    res = client.get(url)
    assert res.status_code == 200
    assert res.headers["Content-Type"] == "image/png"
    assert len(res.content) > 0, "Tile content should not be empty"


@mark.parametrize(
    "host, path",
    [
        ("tiles_url", "/carto/tilejson.json"),
        ("base_url", "/api/v3/carto/tilejson.json"),
        ("base_url", "/api/v3/map/carto/tilejson.json"),
    ],
)
def test_get_macrostrat_base_url(request, host, path):
    """
    Test that we get the proper HOST returned when we request a Macrostrat URL:
    TileJSON names its tiles under the host and prefix it was fetched from.
    """
    url = request.getfixturevalue(host) + path
    res = client.get(url)
    assert res.status_code == 200
    expected = url.removesuffix("tilejson.json")
    assert res.json()["tiles"][0].startswith(expected), res.json()["tiles"]


## The unified API: one application behind the tile host and /api/v3

# Every address of each carto build, as tile host path and main-site path. With
# `CARTO_BUILD=compilation`, /carto is /map/carto's `detail=full` tile.
CARTO_ADDRESSES = {
    "carto": [
        ("tiles_url", "/carto/{z}/{x}/{y}"),
        ("base_url", "/api/v3/carto/{z}/{x}/{y}"),
        ("base_url", "/api/v3/map/carto/{z}/{x}/{y}?detail=full"),
    ],
    "carto-slim": [
        ("tiles_url", "/carto-slim/{z}/{x}/{y}"),
        ("base_url", "/api/v3/carto-slim/{z}/{x}/{y}"),
        ("base_url", "/api/v3/map/carto/{z}/{x}/{y}"),
    ],
}
# A cold render here finishes in a few seconds (see the `tiles-*-uncached` checks).
TILE = {"z": 4, "x": 3, "y": 6}
CACHE_MODES = ["prefer", "force", "bypass"]


def _url(request, host, path, cache=None):
    url = request.getfixturevalue(host) + path.format(**TILE)
    if cache is not None:
        url += ("&" if "?" in url else "?") + f"cache={cache}"
    return url


@mark.parametrize("cache", CACHE_MODES)
@mark.parametrize("build", list(CARTO_ADDRESSES))
def test_carto_addresses_are_byte_identical(request, build, cache):
    """The tile host's legacy address and every /api/v3 address of a carto build
    serve the same bytes in each tile cache mode."""
    # Within one mode only: a cached tile may predate the data a fresh render reads.
    host, path = CARTO_ADDRESSES[build][0]
    reference = client.get(_url(request, host, path, cache))
    assert reference.status_code == 200
    assert reference.headers["Content-Type"] == "application/x-protobuf"
    assert len(reference.content) > 0

    for host, path in CARTO_ADDRESSES[build][1:]:
        url = _url(request, host, path, cache)
        res = client.get(url)
        assert res.status_code == 200, url
        assert res.content == reference.content, url


def test_tile_addresses_share_a_cache_entry(base_url, tiles_url):
    """The tile host rewrites to the /api/v3 address, so the two share one
    Varnish entry."""
    path = unique("/carto/{z}/{x}/{y}".format(**TILE))
    first = client.get(tiles_url + path)
    assert first.headers.get("x-cache") == "miss"
    second = client.get(base_url + "/api/v3" + path)
    assert second.headers.get("x-cache") == "hit"
    assert second.content == first.content


def test_legacy_png_matches_tile_host(base_url, tiles_url):
    """API v2's carto PNG is the tile host's Mapnik tile."""
    api_v2 = client.get(base_url + "/api/v2/maps/burwell/emphasized/1/0/1/tile.png")
    tile_host = client.get(tiles_url + "/carto/1/0/1.png")
    assert tile_host.status_code == 200
    assert tile_host.headers["Content-Type"] == "image/png"
    assert api_v2.content == tile_host.content


def test_tile_host_serves_only_tiles(tiles_url):
    res = client.get(tiles_url + "/columns")
    assert res.status_code == 404


def test_docs_list_every_profile(base_url):
    """Every pod declares every route, so the docs are complete wherever served."""
    paths = client.get(base_url + "/api/v3/openapi.json").json()["paths"]
    for path in ("/columns/{col_id}/geometry", "/map/{slug}/{z}/{x}/{y}", "/cog/info"):
        assert path in paths, path


@mark.parametrize(
    "path",
    [
        "/api/v3/columns/examples",
        "/api/v3/carto/0/0/0",
        "/api/v3/cog/info",
    ],
)
def test_gateway_routes_each_profile_to_its_pods(base_url, path):
    """A pod refuses another profile's paths with 421, so any 421 is a misroute."""
    res = client.get(unique(base_url + path))
    assert res.status_code != 421, res.text
