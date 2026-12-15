"""The rendering pipeline end to end, with a real Mapnik: the CartoCSS compiles
through `carto`, loads, and draws a colored unit and a typed line into a PNG.

Needs Mapnik's Python bindings, which only the service image has, so the image
build runs this (see the Dockerfile); elsewhere it is skipped. No database: the
layers are fed from GeoJSON files in place of the PostGIS datasources.
"""

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from morecantile import Tile

mapnik = pytest.importorskip("mapnik")

from macrostrat.legacy_tileserver import image_tiles  # noqa: E402
from macrostrat.legacy_tileserver.image_tiles import render_tile  # noqa: E402
from macrostrat.legacy_tileserver.image_tiles.mapnik_styles import (  # noqa: E402
    make_mapnik_xml,
)
from macrostrat.tileserver_utils import CachedTileArgs  # noqa: E402

SCALE = "small"
TILE = Tile(x=1, y=0, z=1)  # longitude 0..180, latitude 0..85
UNIT_COLOR = "#0000ff"
# Inside the tile, with a margin, so the center pixel is well within the unit.
UNIT_COORDS = [[[20, 10], [160, 10], [160, 75], [20, 75], [20, 10]]]
LINE_COORDS = [[20, 40], [160, 40]]


# An uncolored unit inside the colored one, as a lake is mapped.
WATER_COORDS = [[[80, 55], [100, 55], [100, 70], [80, 70], [80, 55]]]


def geojson(path: Path, *features: tuple[dict, dict]) -> Path:
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {"type": "Feature", "geometry": geometry, "properties": properties}
                    for geometry, properties in features
                ],
            }
        )
    )
    return path


def load_map(tmp_path, with_line: bool, with_water: bool = False) -> "mapnik.Map":
    features = [
        (
            {"type": "Polygon", "coordinates": UNIT_COORDS},
            {"map_id": 1, "color": UNIT_COLOR},
        )
    ]
    if with_water:
        features.append(
            (
                {"type": "Polygon", "coordinates": WATER_COORDS},
                {"map_id": 2, "color": ""},
            )
        )
    units = geojson(tmp_path / "units.geojson", *features)
    lines = geojson(
        tmp_path / "lines.geojson",
        (
            {"type": "LineString", "coordinates": LINE_COORDS if with_line else []},
            {"line_id": 1, "type": "dike", "direction": ""},
        ),
    )
    _map = mapnik.Map(512, 512)
    mapnik.load_map_from_string(_map, make_mapnik_xml(SCALE))
    for layer in _map.layers:
        if layer.name == f"units_{SCALE}":
            layer.datasource = mapnik.Datasource(type="geojson", file=str(units))
        elif layer.name == f"lines_{SCALE}":
            layer.datasource = mapnik.Datasource(type="geojson", file=str(lines))
    return _map


def png_pixels(png: bytes) -> tuple[int, int, bytes]:
    """Decode a palette PNG: (width, height, rgba)."""
    assert png[25] == 3, "expected a palette PNG"
    image = mapnik.Image.fromstring(png)
    return image.width(), image.height(), image.tostring()


def pixel(rgba: bytes, width: int, x: int, y: int) -> tuple[int, int, int, int]:
    i = 4 * (y * width + x)
    return tuple(rgba[i : i + 4])


def test_cartocss_compiles_and_draws_a_unit_in_its_color(tmp_path):
    png = render_tile(load_map(tmp_path, with_line=False), TILE)
    width, height, rgba = png_pixels(png)
    assert (width, height) == (512, 512)
    # Inside the unit: its legend color, opaque. Outside: nothing drawn.
    assert pixel(rgba, width, 256, 256) == (0, 0, 255, 255)
    assert pixel(rgba, width, 2, 2)[3] == 0


def test_a_typed_line_is_drawn(tmp_path):
    without = png_pixels(render_tile(load_map(tmp_path, with_line=False), TILE))[2]
    with_line = png_pixels(render_tile(load_map(tmp_path, with_line=True), TILE))[2]
    changed = sum(
        1
        for i in range(0, len(without), 4)
        if without[i : i + 4] != with_line[i : i + 4]
    )
    # A line across the unit touches at least its own length in pixels.
    assert changed > 200


def test_an_uncolored_unit_is_cut_out(tmp_path):
    _map = load_map(tmp_path, with_line=False, with_water=True)
    width, _, rgba = png_pixels(render_tile(_map, TILE))
    # Longitude 90, at latitudes 62 (water) and ~33 (the unit).
    assert pixel(rgba, width, 256, 285)[3] == 0
    assert pixel(rgba, width, 256, 400) == (0, 0, 255, 255)


def test_a_tile_no_map_covers_is_empty_and_not_drawn(monkeypatch):
    async def no_sources(request, tile):
        return None

    monkeypatch.setattr(image_tiles, "tile_sources", no_sources)
    state = SimpleNamespace(carto_from_compilation=True, map_pool=None)
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    args = CachedTileArgs(layer="carto-image", tile=TILE, media_type="image/png")
    assert asyncio.run(image_tiles.get_image_tile(request, args)).content == b""
