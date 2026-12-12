"""Map source slugs, and the names derived from them.

A slug is kebab-case: lowercase letters and digits joined by single hyphens.
Postgres identifiers want underscores, so every name built from a slug -- the
`sources.<prefix>_polygons` staging tables, `maps.sources.primary_table` --
takes its prefix from `table_prefix()` rather than from the slug itself.
"""

import re

SLUG_PATTERN = r"^[a-z0-9]+(-[a-z0-9]+)*$"
STAGING_KINDS = ("polygons", "lines", "points")

_SLUG = re.compile(SLUG_PATTERN)
_SEPARATORS = re.compile(r"[^a-z0-9]+")


class InvalidSlug(ValueError):
    pass


def slugify(text: str) -> str:
    """The kebab-case form of any name: runs of other characters become one hyphen."""
    return _SEPARATORS.sub("-", text.lower()).strip("-")


def check_slug(slug: str) -> str:
    """Return `slug` unchanged, or refuse it with the form it should take."""
    if _SLUG.match(slug):
        return slug
    raise InvalidSlug(
        f"Map slug {slug!r} is not kebab-case; use {slugify(slug)!r} "
        "(lowercase letters and digits joined by single hyphens)"
    )


#: The longest slug `maps ingest` can stage. GeoPandas names the spatial index
#: `idx_<prefix>_polygons_geometry`, and Postgres identifiers stop at 63 bytes.
MAX_STAGING_SLUG = 63 - len("idx_") - len("_polygons") - len("_geometry")


def check_staging_slug(slug: str) -> str:
    """`check_slug`, and that the slug's staging tables can be indexed."""
    check_slug(slug)
    if len(slug) > MAX_STAGING_SLUG:
        raise InvalidSlug(
            f"Map slug {slug!r} is {len(slug)} characters; staging tables allow "
            f"{MAX_STAGING_SLUG} (their index names must fit Postgres's 63)"
        )
    return slug


def is_slug(slug: str) -> bool:
    return _SLUG.match(slug) is not None


def slug_forms(value: str) -> tuple[str, ...]:
    """A slug or glob as typed, then with underscores read as hyphens.

    Slugs used underscores until 2026. Matching tries the value as typed first,
    so a map not yet renamed can still be named exactly; after the rename only
    the hyphenated form matches, and old names and globs (`japan_*`) still work.
    """
    kebab = value.replace("_", "-")
    return (value,) if kebab == value else (value, kebab)


def table_prefix(slug: str) -> str:
    """The identifier prefix for a slug's tables: `az-littlehorn-100k` -> `az_littlehorn_100k`."""
    return slug.replace("-", "_")


def staging_table(slug: str, kind: str) -> str:
    """The unqualified staging table name, in the `sources` schema."""
    if kind not in STAGING_KINDS:
        raise ValueError(f"Unknown staging table kind {kind!r}")
    return f"{table_prefix(slug)}_{kind}"
