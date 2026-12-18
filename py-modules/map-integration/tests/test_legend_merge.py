"""A map unit code on several GeMS legend rows (issue #477)."""

import geopandas as G
import pandas as P
from shapely.geometry import box

from macrostrat.map_integration.commands.ingest import (
    merge_metadata_polygons,
    name_dmu_columns,
)


def _polygons(**columns):
    n = len(next(iter(columns.values())))
    return G.GeoDataFrame(
        columns, geometry=[box(i, 0, i + 1, 1) for i in range(n)], crs=4326
    )


def test_repeated_code_keeps_one_row_per_polygon():
    """Rows nothing tells apart give what they agree on, and no more."""
    polygons = _polygons(mapunit=["Qal", "Qal", "Tb", "Kx"])
    legend = P.DataFrame(
        {
            "mapunit": ["Qal", "Qal", "Tb"],
            "name": ["Alluvium", "Alluvium", "Basalt"],
            "descrip": ["source A", "source B", "basalt"],
        }
    )
    notes = []
    merged = merge_metadata_polygons(polygons, legend, "mapunit", notes)
    assert list(merged["mapunit"]) == ["Qal", "Qal", "Tb", "Kx"]
    assert list(merged.index) == list(polygons.index)
    assert list(merged["name"].fillna("")) == ["Alluvium", "Alluvium", "Basalt", ""]
    assert list(merged["descrip"].fillna("")) == ["", "", "basalt", ""]
    assert merged.geometry.equals(polygons.geometry) and merged.crs == 4326
    assert "Qal (2)" in notes[0] and "2 took only what the rows agree on" in notes[0]


def test_copies_of_a_row_lose_nothing():
    polygons = _polygons(mapunit=["Qal", "Qal"])
    legend = P.DataFrame({"mapunit": ["Qal", "Qal"], "descrip": ["sand", "sand"]})
    merged = merge_metadata_polygons(polygons, legend, "mapunit")
    assert list(merged["descrip"]) == ["sand", "sand"]


def test_source_settles_a_compilation_legend():
    """Oregon (NGMDB 118650): a legend row per code per source map."""
    polygons = _polygons(
        mapunit=["Qal", "Qal", "Qal", "Qal"],
        datasourceid=["DAS1", "DAS2", "DAS9", None],
    )
    legend = P.DataFrame(
        {
            "mapunit": ["Qal", "Qal"],
            "descriptionsourceid": ["DAS1", "DAS2"],
            "descrip": ["source A", "source B"],
        }
    )
    notes = []
    merged = merge_metadata_polygons(polygons, legend, "mapunit", notes)
    assert list(merged["descrip"].fillna("")) == ["source A", "source B", "", ""]
    assert "2 by datasourceid matched one row" in notes[0]
    assert "2 took only" in notes[0]


def test_symbol_settles_where_source_does_not():
    """The Montana maps: the polygon's Symbol is on one of the repeated rows."""
    polygons = _polygons(mapunit=["Ts", "Ts", "Ts"], symbol=["12", "13", "13"])
    legend = P.DataFrame(
        {
            "mapunit": ["Ts", "Ts", "Ts"],
            "symbol": ["12", "13", "13"],
            "descrip": ["gravel", "sand", "silt"],
        }
    )
    merged = merge_metadata_polygons(polygons, legend, "mapunit")
    # Symbol 13 is on two rows, so it settles nothing.
    assert list(merged["descrip"].fillna("")) == ["gravel", "", ""]
    assert list(merged["symbol"]) == ["12", "13", "13"]
    named = name_dmu_columns(polygons, merged)
    assert list(named["symbol_from_dmu"].fillna("")) == ["12", "", ""]


def test_legend_without_repeats_is_untouched():
    polygons = _polygons(mapunit=["Qal", "Tb"], age=[None, None])
    legend = P.DataFrame({"mapunit": ["Tb", "Qal"], "age": ["Miocene", "Holocene"]})
    notes = []
    merged = merge_metadata_polygons(polygons, legend, "mapunit", notes)
    assert list(merged["age_meta"]) == ["Holocene", "Miocene"]
    assert notes == []
