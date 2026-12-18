"""Field names are cleaned of markup and punctuation before they are staged."""

import pytest

from macrostrat.map_integration.utils.ingestion_utils import (
    clean_field_name,
    clean_field_names,
)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("over dispersion (%)<sup>c</sup>", "over dispersion pct c"),
        ("k<sub>2</sub>o (%)<sup>d</sup>", "k2o pct d"),
        ("^age@ #1!", "age 1"),
        ("Fe-Ti/Mg", "Fe Ti Mg"),
        ("depth <10 m", "depth 10 m"),
        ("^@#!", "field"),
    ],
)
def test_markup_and_punctuation_are_removed(name, expected):
    assert clean_field_name(name) == expected


def test_plain_names_are_untouched():
    names = ["MapUnit", "geometry", "source_layer", "_id", "Map Unit", "âge"]
    assert clean_field_names(names) == names


def test_a_collision_gets_a_suffix():
    assert clean_field_names(["clay %", "clay pct", "clay (%)"]) == [
        "clay pct_2",
        "clay pct",
        "clay pct_3",
    ]
