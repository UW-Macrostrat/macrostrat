"""Field names with a percent sign, which `to_postgis` cannot write."""

from macrostrat.map_integration.commands.ingest import copy_safe_columns


def test_percent_is_spelled_out():
    assert copy_safe_columns(["mapunit", "overdispersion (%)<sup>c</sup>"]) == [
        "mapunit",
        "overdispersion (pct)<sup>c</sup>",
    ]


def test_other_names_are_untouched():
    names = ["mapunit", "geometry", "source_layer"]
    assert copy_safe_columns(names) == names


def test_a_collision_gets_a_suffix():
    assert copy_safe_columns(["clay pct", "clay %", "clay %"]) == [
        "clay pct",
        "clay pct_2",
        "clay pct_3",
    ]
