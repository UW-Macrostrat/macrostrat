from shapely import box

from macrostrat.map_integration.environment_diff import (
    MapRecord,
    MatchKind,
    diff_maps,
)


def record(source_id, slug, footprint=None, **kwargs):
    defaults = dict(name=slug.replace("-", " ").title(), ref_year="2001", scale="large")
    return MapRecord(source_id, slug, footprint=footprint, **{**defaults, **kwargs})


def kinds(matches):
    return {
        (m.a.slug if m.a else None, m.b.slug if m.b else None): m.kind for m in matches
    }


def test_same_slug_with_different_source_ids_is_the_same_map():
    a = [record(1, "nevada-reno", box(0, 0, 1, 1))]
    b = [record(42, "nevada-reno", box(0, 0, 1, 1))]
    assert kinds(diff_maps(a, b)) == {("nevada-reno", "nevada-reno"): MatchKind.same}


def test_metadata_change_under_same_slug():
    a = [record(1, "nevada-reno", box(0, 0, 1, 1), ref_year="2001")]
    b = [record(1, "nevada-reno", box(0, 0, 1, 1), ref_year="2003")]
    (match,) = diff_maps(a, b)
    assert match.kind == MatchKind.changed
    assert match.differences == ["ref_year"]


def test_same_slug_on_disjoint_footprints_is_a_conflict():
    a = [record(1, "arizona-benson", box(0, 0, 1, 1))]
    b = [record(1, "arizona-benson", box(5, 5, 6, 6))]
    assert diff_maps(a, b)[0].kind == MatchKind.conflict


def test_renamed_map_is_paired_by_footprint_and_name():
    a = [
        record(
            1,
            "arizona-casagrandemountains",
            box(0, 0, 1, 1),
            name="Geologic map of the Casa Grande Mountains",
        )
    ]
    b = [
        record(
            7,
            "arizona-casagrandedgm169",
            box(0, 0, 1, 1.05),
            name="Geologic map of the Casa Grande Mountains, DGM-169",
        )
    ]
    assert kinds(diff_maps(a, b)) == {
        ("arizona-casagrandemountains", "arizona-casagrandedgm169"): MatchKind.renamed
    }


def test_disjoint_footprints_are_never_paired_on_metadata():
    a = [record(1, "quad-a", box(0, 0, 1, 1), name="Geologic map of the X quadrangle")]
    b = [record(2, "quad-b", box(3, 3, 4, 4), name="Geologic map of the X quadrangle")]
    assert kinds(diff_maps(a, b)) == {
        ("quad-a", None): MatchKind.only_a,
        (None, "quad-b"): MatchKind.only_b,
    }


def test_metadata_only_match_is_at_most_possible():
    a = [record(1, "old-slug", None, name="Geology of Somewhere", ref_title="T")]
    b = [record(2, "new-slug", None, name="Geology of Somewhere", ref_title="T")]
    assert kinds(diff_maps(a, b)) == {("old-slug", "new-slug"): MatchKind.possible}


def test_pairing_is_one_to_one():
    a = [record(1, "a1", box(0, 0, 1, 1), name="Map one")]
    b = [
        record(2, "b1", box(0, 0, 1, 1), name="Map one"),
        record(3, "b2", box(0, 0, 1, 1), name="Map one copy"),
    ]
    result = kinds(diff_maps(a, b))
    assert result[("a1", "b1")] == MatchKind.renamed
    assert result[(None, "b2")] == MatchKind.only_b


def test_rough_outline_against_detailed_footprint_is_not_a_conflict():
    a = [record(1, "arizona-baragan", box(0, 0, 1, 1), features=28)]
    b = [record(9, "arizona-baragan", box(0.2, 0.2, 0.5, 0.5), features=28)]
    assert diff_maps(a, b)[0].kind == MatchKind.changed


def test_metadata_only_pair_needs_a_similar_name():
    a = [record(1, "tsuruoka-japan", None, name="TSURUOKA")]
    b = [record(2, "dc-surface", None, name="DC surface geology")]
    assert kinds(diff_maps(a, b)) == {
        ("tsuruoka-japan", None): MatchKind.only_a,
        (None, "dc-surface"): MatchKind.only_b,
    }
