from pytest import mark, raises

from macrostrat.map_utils.slugs import (
    MAX_TABLE_PREFIX,
    InvalidSlug,
    check_slug,
    slug_forms,
    slugify,
    staging_table,
    table_prefix,
)


@mark.parametrize(
    "name, slug",
    [
        ("arizona_adamsmesa", "arizona-adamsmesa"),
        ("arizona_mine mountain", "arizona-mine-mountain"),
        ("arizona_saddlemountain.gdb", "arizona-saddlemountain-gdb"),
        ("umn-usc-_169_34067", "umn-usc-169-34067"),
        ("uncharted_points_only__22253", "uncharted-points-only-22253"),
        ("Geology 1:100,000", "geology-1-100-000"),
        ("ngs-alaska", "ngs-alaska"),
    ],
)
def test_slugify(name, slug):
    assert slugify(name) == slug
    assert check_slug(slug) == slug


@mark.parametrize("slug", ["japan_kyoto", "Japan", "a--b", "-a", "a-", ""])
def test_check_refuses(slug):
    with raises(InvalidSlug):
        check_slug(slug)


def test_tables_take_underscores():
    assert table_prefix("az-littlehorn-100k") == "az_littlehorn_100k"
    assert staging_table("az-littlehorn-100k", "lines") == "az_littlehorn_100k_lines"
    # A shared staging prefix passes through
    assert staging_table("ngs", "polygons") == "ngs_polygons"
    with raises(ValueError):
        staging_table("a", "linework")


def test_selectors_try_the_name_as_typed_first():
    assert slug_forms("japan_*") == ("japan_*", "japan-*")
    assert slug_forms("arizona_mine mountain") == (
        "arizona_mine mountain",
        "arizona-mine mountain",
    )
    assert slug_forms("ngs-*") == ("ngs-*",)


def test_a_long_prefix_is_cut_and_hashed():
    longest = "a" * MAX_TABLE_PREFIX
    assert table_prefix(longest) == longest
    assert len(f"idx_{staging_table(longest, 'polygons')}_geometry") == 63

    slug = "colorado-geological-survey-fort-collins-quadrangle-24k"
    prefix = table_prefix(slug)
    # Pinned: a different result would lose track of tables already staged.
    assert prefix == "colorado_geological_survey_fort_d746f3ba"
    assert len(prefix) <= MAX_TABLE_PREFIX
    assert table_prefix(prefix) == prefix
    assert table_prefix(slug + "-v2") != prefix
