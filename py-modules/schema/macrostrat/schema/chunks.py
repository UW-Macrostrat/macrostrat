"""Collection of Macrostrat's schema chunks.

The database schema is a mix of:

- **discovered** subsystems, found on the filesystem by their frontmatter
  (`discover_chunks`); the first real migration to this convention is ``maps``
  (``schema/maps/`` with an ``_index.sql`` lead file); and
- **explicit** chunks for the parts of ``schema/core`` not yet split out, plus
  the function-backed ``TopologySchema``.

Because the build still relies on filename order, the un-migrated ``core``
remainder is temporarily bracketed *around* the extracted ``maps`` subsystem:
``macrostrat`` = everything before maps (the core relational model + auth),
``core`` = everything after. These two buckets shrink as more subsystems are
pulled out; the dependency chain preserves today's exact application order.
"""

from pathlib import Path
from typing import Optional, Union

from corelle.engine.schema_app import schema_definition as corelle_schema

from macrostrat.app_frame.environments import EnvironmentClass, classes_up_to
from macrostrat.core import APP_OWNER
from macrostrat.core.config import settings
from macrostrat.core.environment import declared_policy_for
from macrostrat.map_topology.config import TopologySchema
from macrostrat.schema_management import SchemaDefinition, discover_chunks
from macrostrat.usage_stats import build_schema_config
from macrostrat.utils import get_logger

log = get_logger(__name__)

# Environment classes in which the development-only layers apply. The same
# scale the write gates use (`env_class` in macrostrat.toml): a laptop and the
# development cluster get the dev definitions and seed data, staging and
# production do not.
_DEV_ENVS = classes_up_to(EnvironmentClass.Development)
_LOCAL_ONLY = classes_up_to(EnvironmentClass.Local)
# Subsystems the public website depends on but that are not (yet) part of the
# production schema: everything up to and including staging.
_STAGING_ENVS = classes_up_to(EnvironmentClass.Staging)

# Foundational files (roles, globals, public schema), applied before everything.
# This is the one chunk that runs as the connector (superuser): it creates roles,
# extensions, and the shared ``public`` schema — DDL an application role can't do —
# so its ``owner`` stays ``None`` and its object ownership stays explicit in the SQL.
_PUBLIC_FILES = ["0000-globals.sql", "0000-roles.sql", "0001-public.sql"]

# Global/cross-owner grants (on ``public``/``topology``/``sources``/the database)
# that only a superuser can issue. Kept out of the application chunks and applied
# last as its own ``owner=None`` chunk, so the app chunks stay purely structural
# and can run as ``macrostrat``. See the 2026-07-17 design note in the feature doc.
_PERMISSIONS_FILE = "9500-permissions.sql"

# Temporary split point: ``maps`` was extracted to ``schema/maps/``. Core entries
# sorting before this name form the "before maps" bucket (``macrostrat``); those
# after form the "after maps" bucket (``core``).
_MAPS_BOUNDARY = "0002-maps"


def _core_dir() -> Path:
    return settings.srcroot / "schema" / "core"


def all_chunks() -> list[SchemaDefinition]:
    """Every schema chunk, independent of environment."""
    schema_dir = settings.srcroot / "schema"
    core = _core_dir()
    public = set(_PUBLIC_FILES)

    entries = sorted(core.iterdir())
    before_maps = [
        p for p in entries if p.name not in public and p.name < _MAPS_BOUNDARY
    ]
    # `after_maps` is the `core` remainder minus the permissions file, which becomes
    # its own superuser-owned chunk applied last.
    after_maps = [
        p for p in entries if p.name > _MAPS_BOUNDARY and p.name != _PERMISSIONS_FILE
    ]

    return [
        SchemaDefinition(name="public", provides=[core / f for f in _PUBLIC_FILES]),
        # "before maps" — the core relational model + auth.
        SchemaDefinition(
            name="macrostrat",
            depends_on=["public"],
            provides=before_maps,
            owner=APP_OWNER,
        ),
        # `maps` is discovered from schema/maps/ (depends_on macrostrat via frontmatter).
        *discover_chunks(schema_dir / "_definitions", owner=APP_OWNER),
        # "after maps" — storage, metadata, tiles, … (still flat).
        SchemaDefinition(
            name="core", depends_on=["maps"], provides=after_maps, owner=APP_OWNER
        ),
        # Global/cross-owner grants, applied last as the connector (superuser).
        SchemaDefinition(
            name="permissions",
            depends_on=["core"],
            provides=[core / _PERMISSIONS_FILE],
        ),
        SchemaDefinition(
            name="development",
            depends_on=["permissions"],
            provides=[schema_dir / "development"],
            environments=_DEV_ENVS,
            owner=APP_OWNER,
        ),
        SchemaDefinition(
            name="local",
            depends_on=["development"],
            provides=[schema_dir / "local"],
            environments=_LOCAL_ONLY,
            owner=APP_OWNER,
        ),
        TopologySchema,
        *_raster_layers_chunks(),
        *discover_chunks(
            schema_dir / "_staging_definitions",
            owner=APP_OWNER,
            environments=_STAGING_ENVS,
        ),
        *discover_chunks(
            schema_dir / "_dev_definitions", owner=APP_OWNER, environments=_DEV_ENVS
        ),
        *build_schema_config(),
        # Plate-rotation models. Corelle owns the SQL; API v3's `/rotate` reads the tables.
        corelle_schema(owner=APP_OWNER, depends_on=["public"]),
    ]


def _raster_layers_chunks() -> list[SchemaDefinition]:
    """The `raster_layers` index, owned by `macrostrat.raster_index`.

    The SQL lives in the library, so indexing and serving can be developed (and
    eventually released) without this repository; here it is just another chunk.
    Optional while the raster libraries are still referenced from local
    checkouts rather than released.
    """
    try:
        from macrostrat.raster_index import schema_files
    except ImportError:
        log.warning(
            "macrostrat.raster_index is not installed; the raster_layers schema "
            "will be left out of the build (and shows as a drop in schema diffs)."
        )
        return []

    return [
        SchemaDefinition(
            name="raster-layers",
            depends_on=["public"],
            provides=schema_files(),
            owner=APP_OWNER,
        ),
        # Groups layers by source; here rather than in the library, as it cites refs.
        SchemaDefinition(
            name="raster-datasets",
            depends_on=["raster-layers", "macrostrat"],
            provides=[settings.srcroot / "schema" / "raster-datasets"],
            owner=APP_OWNER,
        ),
        # The admin interface's PostgREST views over the index.
        SchemaDefinition(
            name="raster-api",
            depends_on=["raster-layers", "raster-datasets", "macrostrat"],
            provides=[settings.srcroot / "schema" / "raster-api"],
            owner=APP_OWNER,
        ),
    ]


def environment_class(env: Union[str, EnvironmentClass, None]) -> EnvironmentClass:
    """The class of a config environment, by name.

    ``None`` means the active environment. A name the config defines resolves
    to its declared ``env_class``; a bare class name (``"development"``) that
    is not also an environment is taken as the class itself, which is what
    tests and one-off builds pass. Anything else fails closed to production,
    as the policy resolver does.
    """
    if isinstance(env, EnvironmentClass):
        return env
    if env is None or env == settings.env:
        policy = getattr(settings, "policy", None)
        if policy is not None:
            return policy.env_class
        env = settings.env
    if env not in settings.all_environments():
        try:
            return EnvironmentClass(str(env).strip().lower())
        except ValueError:
            pass
    return declared_policy_for(settings.config_file, env).env_class


def chunks_for_class(env_class: EnvironmentClass) -> list[SchemaDefinition]:
    """The chunks that apply in environments of *env_class*."""
    env_class = EnvironmentClass(env_class)
    return [c for c in all_chunks() if c.applies_to(env_class)]


def chunks_for_environment(env: Optional[str]) -> list[SchemaDefinition]:
    """The chunks that apply in the named config environment."""
    return chunks_for_class(environment_class(env))
