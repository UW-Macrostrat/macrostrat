"""Column names when layers of one geometry type are concatenated for ingest."""

import geopandas as G
import pandas as P
from shapely.geometry import Point

from macrostrat.map_integration.commands.ingest import lowercase_columns
from macrostrat.map_integration.utils.gems_utils import (
    map_points_to_preferred_fields,
)


def _points():
    """GenericPoints spells the field `Type`; a wells layer spells it `TYPE`."""
    generic = G.GeoDataFrame(
        {"Type": ["sample"], "Label": ["a"]}, geometry=[Point(0, 0)], crs=4326
    )
    wells = G.GeoDataFrame(
        {"TYPE": ["water well"], "Depth": [120]}, geometry=[Point(1, 1)], crs=4326
    )
    return G.GeoDataFrame(P.concat([generic, wells], ignore_index=True))


def test_case_variants_fold_into_one_column():
    df = lowercase_columns(_points())
    assert list(df.columns) == ["type", "label", "geometry", "depth"]
    assert list(df["type"]) == ["sample", "water well"]
    assert df.crs == 4326 and df.geometry.name == "geometry"


def test_distinct_names_are_only_lowercased():
    df = G.GeoDataFrame({"Type": ["x"]}, geometry=[Point(0, 0)], crs=4326)
    assert list(lowercase_columns(df).columns) == ["type", "geometry"]


def test_points_with_case_variant_type_reach_point_type():
    """This raised `Cannot set a DataFrame with multiple columns to the single
    column point_type` in `copy_columns`."""
    df, _, _ = map_points_to_preferred_fields(lowercase_columns(_points()), "", "")
    assert list(df["point_type"]) == ["sample", "water well"]
