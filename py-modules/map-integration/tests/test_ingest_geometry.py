"""Geometry clean-up before the write to staging (issue 475)."""

import geopandas as G
from shapely import wkb
from shapely.geometry import LineString, Point

from macrostrat.map_integration.commands.ingest import (
    drop_empty_geometries,
    strip_z,
)

# A 3D point with NaN coordinates: empty, but still carrying a Z.
NAN_POINT_Z = wkb.loads(bytes.fromhex("01E9030000" + "000000000000F87F" * 3))


def test_strip_z_drops_z_from_an_empty_point():
    assert NAN_POINT_Z.is_empty and NAN_POINT_Z.has_z
    assert not strip_z(NAN_POINT_Z).has_z


def test_strip_z():
    assert strip_z(None) is None
    flat = Point(1, 2)
    assert strip_z(flat) is flat
    assert strip_z(Point(1, 2, 3)) == Point(1, 2)
    line = strip_z(LineString([(0, 0, 5), (1, 1, 6)]))
    assert not line.has_z and line.equals(LineString([(0, 0), (1, 1)]))


def test_drop_empty_geometries_counts_what_it_drops():
    df = G.GeoDataFrame(
        {"id": [1, 2, 3, 4]},
        geometry=[Point(1, 2, 3), NAN_POINT_Z, None, Point()],
    )
    kept, dropped = drop_empty_geometries(df)
    assert dropped == 2
    assert kept["id"].tolist() == [1, 3]
