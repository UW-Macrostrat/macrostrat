import os
from datetime import datetime
from typing import Annotated, Optional, Required

os.environ["USE_PYGEOS"] = "0"

import re
from pathlib import Path
from sys import stdin

from psycopg.sql import Identifier
from rich.console import Console
from typer import Argument, Option

from macrostrat.app_frame.environments import AccessScope
from macrostrat.core import app
from macrostrat.core.exc import MacrostratError
from macrostrat.core.safety import require_write_access, writes
from macrostrat.database import Database
from macrostrat.map_integration.commands.prepare_fields import _prepare_fields
from macrostrat.map_integration.commands.prepare_fields.utils import PointsTableUpdater

# from macrostrat.map_integration.pipeline import ingest_map
from macrostrat.map_integration.process.geometry import create_bounds
from macrostrat.map_integration.utils.ingestion_utils import (
    find_gis_files,
    process_sources_metadata,
    resolve_slug_from_path,
)
from macrostrat.map_integration.utils.map_info import (
    MapExclude,
    MapSelector,
    MapState,
    get_map_info,
    resolve_maps,
)
from macrostrat.map_integration.utils.s3_file_management import *
from macrostrat.map_utils import StorageConfig, delete_map
from macrostrat.map_utils.slugs import check_slug, staging_table

from . import pipeline
from .commands.copy_sources import copy_macrostrat_sources
from .commands.diff_sources import diff_sources
from .commands.fix_geometries import fix_geometries_command
from .commands.ingest import ingest_map
from .commands.prepare_fields import prepare_fields
from .commands.set_srid import apply_srid
from .commands.source_info import source_info
from .commands.sources import map_sources
from .commands.staging_normalize import normalize_cli
from .database import get_database
from .migrations import run_migrations
from .package.cli import export_command, patch_command
from .pipeline import upload_file
from .process import cli as _process
from .process.insert import _delete_map_data
from .utils import IngestionCLI, MapInfo, table_exists

help_text = f"""Ingest maps into Macrostrat.

Active map: [bold cyan]{app.state.get("active_map")}[/]
"""
console = Console()
cli = IngestionCLI(no_args_is_help=True, name="map-ingestion", help=help_text)


@cli.command(name="set-active")
def set_active_map(map: MapInfo = None):
    """Set the active map for the current session."""
    if map is None:
        app.console.print("Clearing active map")
    else:
        app.console.print(f"Setting active map to [item]{map.slug}")
    app.state.set("active_map", map.slug)


cli.add_command(ingest_map, name="ingest")
cli.add_command(export_command, name="export")
cli.add_command(patch_command, name="patch")
cli.add_command(
    prepare_fields,
    name="prepare-fields",
    deprecated=True,
    help="Prepare empty fields for manual cleaning. Superseded by"
    " `maps sources normalize`, which also reports, repairs and re-runs safely;"
    " kept for --all and --recover.",
)


@cli.command(name="create-tables")
def create_tables(
    slug: str = Argument(..., help="Slug for the source"),
    kind: list[str] = Option(
        None,
        "--kind",
        "-k",
        help="Table kinds to create; repeatable. Defaults to all three.",
    ),
    srid: int = Option(4326, help="SRID for the geometry columns"),
):
    """Create empty `sources.*` staging tables at the current standard.

    For data that does not arrive as a GIS file, where `prepare-fields` has no
    table to bring up to standard. Source-specific columns are not expressible
    here -- pass `extra_columns` to `create_source_tables` from an ingestion
    script for those.
    """
    from .source_tables import COLUMN_SPECS, create_source_tables

    db = get_database()
    kinds = tuple(kind) if kind else tuple(COLUMN_SPECS)
    for name in create_source_tables(db, check_slug(slug), kinds=kinds, srid=srid):
        console.print(f"[green]created[/] {name}")


cli.add_command(fix_geometries_command, name="fix-geometries")
cli.add_command(apply_srid, name="apply-srid")

_pipeline = IngestionCLI(
    no_args_is_help=True, help="Ingest map data from archive files."
)
# upload-file, ingest-map, ingest-csv and init-map are intentionally NOT
# registered: `macrostrat maps staging` covers the same ground (s3-upload,
# ingest, bulk-ingest) and is the maintained path. The functions still exist in
# pipeline.py and remain importable — only the CLI entry points are withdrawn.
# See the module docstring in pipeline.py.
_pipeline.add_command(
    pipeline.run_polling_loop, name="run-polling-loop", rich_help_panel="Daemons"
)
cli.add_typer(_pipeline, name="pipeline")

cli.add_typer(_process, name="process")

cli.add_command(source_info, name="info")


sources = IngestionCLI(no_args_is_help=True)
sources.add_command(copy_macrostrat_sources, name="copy")
sources.add_command(map_sources, name="list")
sources.add_command(diff_sources, name="diff")


def _staging_storage_config() -> "StorageConfig | None":
    """Build a StorageConfig from Macrostrat settings, or None if unconfigured."""
    endpoint = app.settings.get("storage.endpoint")
    bucket = app.settings.get("storage.bucket_name")
    if not endpoint or not bucket:
        return None
    return StorageConfig(
        endpoint=endpoint,
        access_key=app.settings.get("storage.access_key"),
        secret_key=app.settings.get("storage.secret_key"),
        bucket=bucket,
        secure=True,
    )


@sources.command(name="normalize")
def normalize_sources(
    maps: MapSelector,
    exclude: MapExclude = None,
    state: MapState = None,
    dry_run: bool = Option(False, "--dry-run", help="Report changes without writing"),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """Make maps' staging tables ready to insert.

    Brings each table to the standard columns (what `prepare-fields` did): the
    geometry column named `geom`, `_pkid`, `source_id`, and legacy intervals and
    `omit`, filled only where empty. Then changes single-part geometry columns
    to multi, repairs invalid geometries, and fills an empty orig_id from a column
    that obviously identifies features: integer-valued, never null, and unique or
    nearly so.
    """
    from .commands.normalize_sources import normalize

    db = get_database()
    selected = resolve_maps(db, maps, exclude=exclude, state=state)
    if not dry_run:
        require_write_access(
            AccessScope.Data,
            assume_yes=yes,
            action=f"normalizing staging tables of {len(selected)} map(s)",
        )
    for m in selected:
        console.print(f"[bold]{m.slug}[/] [dim]#{m.id}[/]")
        reports = normalize(db, m, apply=not dry_run)
        if not reports:
            console.print("  [yellow]no staging tables[/]")
        for report in reports:
            if not report.changes and not report.notes:
                console.print(f"  [dim]{report.table}: nothing to do[/]")
            for change in report.changes:
                console.print(f"  {report.table}: [green]{change}[/]")
            for note in report.notes:
                console.print(f"  {report.table}: [yellow]{note}[/]")
        if not dry_run:
            db.session.commit()
    if dry_run:
        console.print("[dim]Dry run; nothing was written[/]")


@sources.command(name="delete")
def delete_sources(
    slug: list[str] = Argument(
        None,
        help="Slugs or source ids; or a file listing one per line; or - for stdin. "
        "Optional with --ilike or --since.",
    ),
    dry_run: bool = Option(False, "--dry-run"),
    all_data: bool = Option(False, "--all-data"),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
    # Annotated, so that a caller passing no --since gets None rather than the
    # Option itself (`macrostrat run arizona delete` calls this directly).
    since: Annotated[
        Optional[datetime],
        Option(
            "--since",
            formats=["%Y-%m-%d"],
            help="Only maps first ingested on or after this date "
            "(maps_metadata.ingest_process.created_on). With no slugs, every "
            "such map.",
        ),
    ] = None,
    ilike: Annotated[
        Optional[list[str]],
        Option(
            "--ilike",
            help="Every map whose slug matches this ILIKE pattern, e.g. "
            "'arizona_adgm%'. Repeat for any of several.",
        ),
    ] = None,
):
    """Delete sources from the map ingestion database.

    Name the maps, match their slugs with --ilike, or both. --since then keeps
    only those first ingested on or after a date; on its own, it takes every
    such map. A map's date is its earliest ingest-process row, so a map first
    ingested earlier and re-ingested since is kept.
    """
    db = get_database()
    slug = list(slug or [])
    ilike = list(ilike or [])
    if not slug and not ilike and since is None:
        raise MacrostratError("Name the maps to delete, or pass --ilike or --since")

    if not stdin.isatty() and len(slug) == 1 and slug[0] == "-":
        slug = [line.strip() for line in stdin]
    elif len(slug) == 1 and os.path.isfile(slug[0]):
        with open(slug[0]) as file:
            slug = [line.strip() for line in file if line.strip()]

    # Resolved before anything is deleted, so one bad name stops the whole batch
    maps = []
    missing = []
    for identifier in slug:
        try:
            maps.append(get_map_info(db, identifier))
        except MacrostratError:
            missing.append(identifier)
    if missing:
        raise MacrostratError(
            f"No map found for {len(missing)} of {len(slug)} names",
            details="\n".join(missing),
        )

    if ilike:
        matched = (
            db.run_query(
                "SELECT source_id FROM maps.sources"
                " WHERE slug ILIKE ANY(CAST(:patterns AS text[])) ORDER BY source_id",
                dict(patterns=ilike),
            )
            .scalars()
            .all()
        )
        print(f"{len(matched)} map(s) with a slug ILIKE {' or '.join(ilike)}")
        named = {m.id for m in maps}
        maps += [get_map_info(db, i) for i in matched if i not in named]

    if since is not None:
        ingested = {
            row.source_id: row.created_on
            for row in db.run_query(
                """
                SELECT source_id, min(p.created_on) AS created_on
                FROM maps_metadata.ingest_process p
                JOIN maps.sources USING (source_id)
                GROUP BY source_id
                HAVING min(created_on) >= CAST(:since AS date)
                """,
                dict(since=since.date()),
            )
        }
        if slug or ilike:
            for m in maps:
                if m.id not in ingested:
                    print(
                        f"Keeping {m.slug} ({m.id}): not ingested since {since.date()}"
                    )
            maps = [m for m in maps if m.id in ingested]
        else:
            maps = [get_map_info(db, source_id) for source_id in sorted(ingested)]
        print(f"{len(maps)} map(s) first ingested on or after {since.date()}")

    if not maps:
        print("No maps to delete.")
        return

    if dry_run:
        print("Deleting maps:")
        print("  " + "\n  ".join(f"{m.slug} ({m.id})" for m in maps))

        print("\nDry run; not actually deleting anything")
        return

    # Gated here rather than by decorator so that --dry-run needs no
    # authorization, and so the prompt can say how many maps are at stake —
    # the slug list can come from a file or stdin, so the caller may not have
    # counted them.
    require_write_access(
        AccessScope.Data,
        assume_yes=yes,
        action=(
            f"deletion of {len(maps)} map source(s)"
            + (" and their published data" if all_data else "")
        ),
    )

    storage = _staging_storage_config()
    for m in maps:
        print(f"Deleting map {m.slug} ({m.id})")
        # Published data goes first, while the source row it references remains;
        # the staging delete is the shared, GIS-free helper in macrostrat.map_utils.
        if all_data:
            _delete_map_data(db, m.id)

        delete_map(db, m.slug, storage=storage)


@cli.command(name="change-slug")
def change_slug(
    map: MapInfo,
    new_slug: str,
    dry_run: bool = False,
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """Change a map's slug."""

    db = get_database()

    new_slug = check_slug(new_slug)

    if new_slug == map.slug:
        return

    # Gated imperatively so that a dry run needs no authorization.
    if not dry_run:
        require_write_access(
            AccessScope.Data,
            assume_yes=yes,
            action=f"slug change {map.slug} → {new_slug}",
        )

    print(f"Changing slug for map {map.id} from {map.slug} to {new_slug}")

    # Check that the new slug is not already in use
    existing = db.run_query(
        "SELECT source_id FROM maps.sources WHERE slug = :slug",
        dict(slug=new_slug),
    ).fetchone()
    if existing is not None:
        raise ValueError(f"Slug {new_slug} already in use")

    with db.transaction():
        # Change sources table names
        for table in ["polygons", "lines", "points"]:
            old_table = staging_table(map.slug, table)
            new_table = staging_table(new_slug, table)
            if not table_exists(db, old_table, schema="sources"):
                continue

            if dry_run:
                print(f"Would rename {old_table} to {new_table}")
                continue
            db.run_query(
                "ALTER TABLE {old_table} RENAME TO {new_table}",
                dict(
                    old_table=Identifier("sources", old_table),
                    new_table=Identifier(new_table),
                ),
            )

        if dry_run:
            return

        db.run_query(
            """
            UPDATE maps.sources SET slug = :new_slug,
              primary_table = CASE WHEN primary_table = :old_polygons
                THEN :new_polygons ELSE primary_table END,
              primary_line_table = CASE WHEN primary_line_table = :old_lines
                THEN :new_lines ELSE primary_line_table END
            WHERE source_id = :source_id
            """,
            dict(
                new_slug=new_slug,
                source_id=map.id,
                old_polygons=staging_table(map.slug, "polygons"),
                new_polygons=staging_table(new_slug, "polygons"),
                old_lines=staging_table(map.slug, "lines"),
                new_lines=staging_table(new_slug, "lines"),
            ),
        )
        db.session.commit()
        print(f"Changed slug from {map.slug} to {new_slug}")


@cli.command(name="update-status")
@writes(AccessScope.Data, action="map status update")
def update_status(
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """Update the status of all maps."""
    from .status import update_status_for_all_maps

    db = get_database()

    update_status_for_all_maps(db)


# TODO: integrate this migration command with the main database migrations
def _run_migrations(database: str = None):
    """Run migrations to convert a Macrostrat v1 sources table to v2 format."""
    db = get_database()

    database_url = db.engine.url
    _db = db
    if database is not None:
        if database.startswith("postgres") and "//" in database:
            database_url = database
        else:
            database_url = database_url.set(database=database)
        _db = Database(database_url)

    print(f"Running migrations on {database_url}")

    run_migrations(_db)


sources.add_command(_run_migrations, name="migrate-schema")

cli.add_typer(sources, name="sources", help="Manage map sources")

# ______________________________________________________________________________________________________________________

staging_cli = IngestionCLI(no_args_is_help=True, help="Staging pipeline & storage")
cli.add_typer(staging_cli, name="staging")


PIPELINE_HELP = (
    "`gems` merges the map's DescriptionOfMapUnits legend, from its .gdb or its "
    "single .gpkg. Without it, no legend is merged."
)


def legend_source(map_path: Path, gis_files: list[Path], pipeline: str | None):
    """The metadata path and ingest pipeline for a map, from the pipeline asked
    for; never inferred from the extension. GeMS reads the legend from the map's
    database: the .gdb itself, or its one GeoPackage."""
    if pipeline not in (None, "gems"):
        raise ValueError(f"Unknown --pipeline {pipeline!r}; the only one is `gems`.")
    if pipeline is None:
        return map_path, "none"
    if map_path.suffix.lower() == ".gdb":
        return map_path, "gems"
    gpkgs = [f for f in gis_files if f.suffix.lower() == ".gpkg"]
    if len(gpkgs) != 1:
        raise ValueError(f"--pipeline gems needs a .gdb or a single .gpkg: {map_path}")
    return gpkgs[0], "gems"


def staging(
    data_path: str,
    prefix: str = Option(..., help="Slug region prefix to avoid collisions"),
    pipeline: str = Option(None, help=PIPELINE_HELP),
    merge_key: str = Option(
        "mapunit",
        help="primary key to left join the metadata into the sources polygons/lines/points table",
    ),
    meta_table: str = Option(
        "polygons",
        help="Options: polygons, lines, or points. specifies the table in which the legend metadata is merged into. It defaults to sources polygons",
    ),
    crs: str = Option(
        None, help="Force CRS for layers missing projection, e.g. EPSG:26911"
    ),
    filter: str = Option(None, help="Filter applied to GIS file selection"),
):
    """
    Ingest a map, update metadata, prepare fields, and build geometries.
    """
    db = get_database()

    slug, name, ext = resolve_slug_from_path(prefix, Path(data_path))
    print(f"Ingesting {slug} from {data_path}")

    gis_files, excluded_files = find_gis_files(Path(data_path), filter=filter)
    if not gis_files:
        raise ValueError(f"No GIS files found in {data_path}")

    print(f"Found {len(gis_files)} GIS file(s)")
    for path in gis_files:
        print(f"{path}")

    if excluded_files:
        print(f"Excluded {len(excluded_files)} file(s) due to filter:")
        for path in excluded_files:
            print(f"{path}")

    meta_path, ingest_pipeline = legend_source(Path(data_path), gis_files, pipeline)
    ingest_results = ingest_map(
        slug,
        gis_files,
        pipeline=ingest_pipeline,
        if_exists="replace",
        meta_path=meta_path,
        merge_key=merge_key,
        meta_table=meta_table,
        crs=crs,
    )

    source_id = db.run_query(
        "SELECT source_id FROM maps.sources WHERE slug = :slug",
        dict(slug=slug),
    ).scalar()

    if source_id is None:
        raise RuntimeError(f"Could not find source for slug {slug}")

    # add metadata from AZ map scraper /Users processed_item_urls.csv
    sources_mapping = process_sources_metadata(slug, Path(data_path), None)

    if sources_mapping is not None:
        db.run_sql(
            """
            UPDATE maps.sources
            SET name = :name,
                scale = :scale,
                ingested_by = :ingested_by,
                url = :url,
                ref_title = :ref_title,
                authors = :authors,
                ref_year = :ref_year,
                ref_source = :ref_source,
                isbn_doi = :isbn_doi,
                license = :license,
                keywords = :keywords,
                language = :language,
                description = :description
            WHERE source_id = :source_id
            """,
            dict(
                name=sources_mapping["name"] or name,
                scale="large",
                ingested_by="macrostrat-admin",
                source_id=source_id,
                url=sources_mapping["url"],
                ref_title=sources_mapping["ref_title"],
                authors=sources_mapping["authors"],
                ref_year=sources_mapping["ref_year"],
                ref_source=sources_mapping["ref_source"],
                isbn_doi=sources_mapping["isbn_doi"],
                license=sources_mapping["license"],
                keywords=sources_mapping["keywords"],  # array
                language=sources_mapping["language"],
                description=sources_mapping["description"],
            ),
        )

    else:
        db.run_sql(
            "UPDATE maps.sources SET name = :name, scale = :scale, ingested_by = :ingested_by WHERE source_id = :source_id",
            dict(
                name=name,
                scale="large",
                ingested_by="macrostrat-admin",
                source_id=source_id,
            ),
        )

    # add map_url later
    db.run_sql(
        """
        INSERT INTO maps_metadata.ingest_process (state, source_id, ingested_by, ingest_pipeline, comments, polygon_state, line_state, point_state)
        VALUES (:state, :source_id, :ingested_by, :ingest_pipeline, :comments, :polygon_state, :line_state, :point_state);
        """,
        dict(
            state=ingest_results["state"],
            source_id=source_id,
            ingested_by="macrostrat-admin",
            ingest_pipeline=ingest_results["ingest_pipeline"],
            comments=ingest_results["comments"],
            polygon_state=ingest_results["polygon_state"],
            line_state=ingest_results["line_state"],
            point_state=ingest_results["point_state"],
        ),
    )

    cmd_upload_dir(slug=slug, data_path=Path(data_path), ext=ext)

    map_info = get_map_info(db, slug)
    _prepare_fields(map_info)
    create_bounds(db, map_info)

    console.print(
        f"[green] \n Finished staging setup for {slug}. "
        f"View map here: https://dev.macrostrat.org/maps/ingestion/{source_id}/ [/green] \n"
    )


staging_cli.add_command(staging, name="ingest")
staging_cli.command("delete")(delete_sources)
staging_cli.add_typer(normalize_cli, name="normalize")

# ------------------------------------------
# commands nested under 'macrostrat maps staging...'


@staging_cli.command("reingest-points")
@writes(AccessScope.Data, action="points re-ingestion")
def cmd_reingest_points(
    data_path: str = ...,
    prefix: str = Option(..., help="Slug region prefix, same value used at ingest"),
    crs: str = Option(None, help="Force CRS for layers missing projection"),
    pipeline: str = Option(None, help=PIPELINE_HELP),
    filter: str = Option(None, help="Filter applied to GIS file selection"),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """
    Re-ingest ONLY the points layer for an already-staged map.

    Replaces sources.<slug>_points and re-adds its preferred columns. Polygons and
    lines are untouched, and nothing is written to ingest_process or S3, so the
    existing ingest record and uploaded archive stay as they are.

    Any manual or normalize-* work already done on the points table is lost --
    re-run 'macrostrat run arizona --layer points normalize-az' (in
    data-integration) afterward.
    """
    slug = _reingest_points_for_path(
        Path(data_path), prefix, crs=crs, filter=filter, pipeline=pipeline
    )
    console.print(
        f"[green]Done:[/green] re-ingested sources.{staging_table(slug, 'points')}. "
        "Now run: [bold]macrostrat run arizona "
        f"--slug {slug} --layer points normalize-az --apply[/bold]"
    )


def _reingest_points_for_path(
    data_path: Path,
    prefix: str,
    crs: str = None,
    filter: str = None,
    pipeline: str = None,
) -> str:
    """Re-ingest the points layer for one map directory. Returns the slug."""
    db = get_database()

    slug, name, ext = resolve_slug_from_path(prefix, data_path)
    source_id = db.run_query(
        "SELECT source_id FROM maps.sources WHERE slug = :slug",
        dict(slug=slug),
    ).scalar()
    if source_id is None:
        raise RuntimeError(
            f"No maps.sources row for slug {slug}. Run 'staging ingest' first."
        )

    gis_files, excluded_files = find_gis_files(data_path, filter=filter)
    if not gis_files:
        raise ValueError(f"No GIS files found in {data_path}")

    console.print(
        f"[bold]Re-ingesting points only[/bold] for [cyan]{slug}[/cyan] "
        f"(source_id={source_id}) from {len(gis_files)} file(s)"
    )

    meta_path, ingest_pipeline = legend_source(data_path, gis_files, pipeline)
    ingest_map(
        slug,
        gis_files,
        pipeline=ingest_pipeline,
        if_exists="replace",
        meta_path=meta_path,
        merge_key="mapunit",
        meta_table="points",
        crs=crs,
        feature_types=["Point"],
    )

    # Re-add _pkid, source_id, and the preferred point columns to the new table.
    PointsTableUpdater(db, staging_table(slug, "points"), "sources").run(source_id)
    return slug


@staging_cli.command("bulk-reingest-points")
@writes(AccessScope.Data, action="bulk points re-ingestion")
def cmd_bulk_reingest_points(
    data_path: str = ...,
    prefix: str = Option(..., help="Slug region prefix, same value used at ingest"),
    only: str = Option(None, help="Process a single subdirectory name."),
    start_after: str = Option(
        None, help="Resume: skip subdirectories up to and including this name."
    ),
    crs: str = Option(None, help="Force CRS for layers missing projection"),
    pipeline: str = Option(None, help=PIPELINE_HELP),
    filter: str = Option(None, help="Filter applied to GIS file selection"),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """
    Re-ingest ONLY the points layer for every map subdirectory under DATA_PATH.

    Same guarantees as 'reingest-points', applied per map: polygons, lines,
    maps.sources metadata, ingest_process, and S3 are all left alone. A map that
    fails is reported and the run continues.
    """
    parent = Path(data_path)
    if not parent.exists() or not parent.is_dir():
        raise ValueError(f"{data_path} is not a valid directory.")

    region_dirs = sorted(p for p in parent.iterdir() if p.is_dir())
    if only is not None:
        region_dirs = [p for p in region_dirs if p.name == only]
        if not region_dirs:
            raise ValueError(f"No subdirectory named '{only}' in {data_path}")
    elif start_after is not None:
        names = [p.name for p in region_dirs]
        if start_after not in names:
            raise ValueError(f"No subdirectory named '{start_after}' in {data_path}")
        region_dirs = region_dirs[names.index(start_after) + 1 :]

    done: list[str] = []
    failed: list[tuple[str, str]] = []

    for position, region_path in enumerate(region_dirs, start=1):
        console.print(
            f"\n[bold cyan]({position}/{len(region_dirs)}) {region_path.name}[/bold cyan]"
        )
        try:
            done.append(
                _reingest_points_for_path(
                    region_path, prefix, crs=crs, filter=filter, pipeline=pipeline
                )
            )
        except Exception as e:
            failed.append((region_path.name, f"{type(e).__name__}: {e}"))
            console.print(f"[red]Failed[/red] [bold]{region_path.name}[/bold]: {e}")

    console.print(
        f"\n[green]Finished:[/green] {len(done)}/{len(region_dirs)} map(s) re-ingested"
    )
    for name, message in failed:
        console.print(f"  [red]{name}[/red]: {message}")
    if done:
        console.print(
            "\nNow run: [bold]macrostrat run arizona --layer points "
            "normalize-az --apply[/bold]"
        )


@staging_cli.command("s3-upload")
def cmd_upload_dir(
    slug: str = ...,
    data_path: Path = ...,
    ext: str = Option(".gdb", help="extension of the data path"),
):
    """Upload a local directory to the staging bucket under SLUG/."""
    db = get_database()
    source_id = db.run_query(
        "SELECT source_id FROM maps.sources WHERE slug = :slug",
        dict(slug=slug),
    ).scalar()
    # source_id is the ingest_process key, so there's nothing to look up beyond
    # confirming the row exists (at most one per source).
    ingest_source_id = db.run_query(
        """
        SELECT source_id
        FROM maps_metadata.ingest_process
        WHERE source_id = :source_id
        """,
        dict(source_id=source_id),
    ).scalar()
    res = staging_upload_dir(slug, data_path, db, ingest_source_id)
    pretty_res = json.dumps(res, indent=2)
    console.print(f"[green] Processed files \n {pretty_res} [/green]")
    return


@staging_cli.command("s3-delete")
@writes(AccessScope.Data, action="staging bucket deletion")
def cmd_delete_dir(
    slug: str = ...,
    file_name: str = Option(
        None, help="deletes a specified file within the slug directory."
    ),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
):
    """Delete all objects under SLUG/ in the staging bucket."""
    db = get_database()
    staging_delete_dir(slug, db)
    console.print(
        f"[green] Successfully deleted objects within the s3 bucket under slug: {slug} [/green]"
    )


@staging_cli.command("s3-list")
def cmd_list_dir(
    slug: str = Option(
        ...,
        help="lists all files within a slug directory. Input 'all' to list all the slug directories.",
    ),
    page_token: int = Option(0, "--page-token", "-t", help="Offset to start from"),
    page_size: int = Option(20, "--page-size", "-s", help="Items per page"),
):
    """List paginated files under SLUG."""

    token = page_token
    count = 0
    while True:
        page = staging_list_dir(slug, page_token=token, page_size=page_size)
        for f in page["files"]:
            console.print(f"[blue]{f}[/blue]")
            count += 1

        if page["next_page_token"] is None:
            console.print(f"[green]Total files: {count}[/green]")
            print("\n-- End of list --")
            break
        console.print(f"[green]Scrolled through: {count} files[/green]")

        resp = input("\nPress 'enter' for next page, or 'q' to exit: ").strip().lower()
        if resp in ("exit", "quit", "q"):
            break
        token = page["next_page_token"]


@staging_cli.command("s3-download")
def cmd_download_dir(
    slug: str = ...,
    dest_path: pathlib.Path = Option(
        ..., help="Local destination path to save slug directory to."
    ),
):
    """Download a staging filename_prefix to a local directory."""
    res = staging_download_dir(slug=slug, dest_path=dest_path)
    console.print(f"[green] Download successful![/green]")
    console.print(json.dumps(res, indent=2))


@staging_cli.command("convert-e00")
def convert_e00_to_gpkg(
    data_path: str = Option(..., help="Directory containing .e00 files"),
    slug: str = Option(..., help="Output basename (no .gpkg needed)"),
    a_srs: str = Option(None, help="Assign CRS like EPSG:4326 (optional)"),
):
    data_dir = Path(data_path).expanduser().resolve()
    out_gpkg = data_dir / f"{slug}.gpkg"
    e00_files = sorted(data_dir.glob("*.e00"))

    if not e00_files:
        raise ValueError(f"No .e00 files found in {data_dir}")

    # Start fresh to avoid half-written / invalid gpkg
    if out_gpkg.exists():
        out_gpkg.unlink()

    def list_layers(e00_path: Path) -> set[str]:
        p = subprocess.run(
            ["ogrinfo", "-ro", "-so", str(e00_path)],
            capture_output=True,
            text=True,
        )
        text_out = (p.stdout or "") + "\n" + (p.stderr or "")
        layers = set()
        for line in text_out.splitlines():
            line = line.strip()
            if ":" in line and "(" in line:
                left = line.split(":", 1)[1].strip()
                name = left.split("(", 1)[0].strip()
                if name:
                    layers.add(name)
        return layers

    def run(cmd):
        p = subprocess.run(cmd, capture_output=True, text=True)
        return p.returncode, (p.stdout or ""), (p.stderr or "")

    created = False

    # common args to make gpkg consistent
    common = [
        "-lco",
        "SPATIAL_INDEX=YES",
        "-lco",
        "GEOMETRY_NAME=geometry",
    ]
    if a_srs:
        common += ["-a_srs", a_srs]

    def ogr2ogr_write(src_e00: Path, src_layer: str, dst_layer: str):
        nonlocal created

        cmd = ["ogr2ogr", "-f", "GPKG"]
        if created:
            cmd += ["-update", "-append"]
        else:
            cmd += ["-overwrite"]

        cmd += [
            str(out_gpkg),
            str(src_e00),
            src_layer,
            "-nln",
            dst_layer,
            "-nlt",
            "PROMOTE_TO_MULTI",
        ] + common

        rc, out, err = run(cmd)
        if rc != 0:
            print(
                f"[ERROR] ogr2ogr failed for {src_e00.name}:{src_layer} -> {dst_layer}"
            )
            print(err.strip() or out.strip())
            return False

        created = True
        return True

    for f in e00_files:
        base = f.stem
        layers = list_layers(f)

        line_layers = [lyr for lyr in ("ARC",) if lyr in layers]
        point_layers = [lyr for lyr in ("CNT", "LAB", "POINT") if lyr in layers]
        poly_layers = [lyr for lyr in ("PAL", "AREA") if lyr in layers]

        for lyr in line_layers:
            ogr2ogr_write(f, lyr, f"{base}_lines")

        for lyr in point_layers:
            ogr2ogr_write(f, lyr, f"{base}_points")

        for lyr in poly_layers:
            ogr2ogr_write(f, lyr, f"{base}_polygons")

        print(f"{f.name}: layers={sorted(layers)}")

    if not created:
        raise RuntimeError(
            "No layers were successfully written; output gpkg not created."
        )

    # sanity check: can GDAL read it?
    p = subprocess.run(
        ["ogrinfo", "-ro", "-so", str(out_gpkg)], capture_output=True, text=True
    )
    if p.returncode != 0:
        raise RuntimeError(f"Created file but ogrinfo cannot read it:\n{p.stderr}")

    print(f"Done: {out_gpkg}")


# ----------------------------------------------------------------------------------------------------------------------


@staging_cli.command("bulk-ingest")
@writes(AccessScope.Data, action="bulk map ingestion")
def staging_bulk(
    data_path: str,
    prefix: str = Option(..., help="Slug filename_prefix to avoid collisions"),
    merge_key: str = Option(
        "mapunit",
        help="primary key to left join the metadata into the sources polygons/lines/points table",
    ),
    meta_table: str = Option(
        "polygons",
        help="Options: polygons, lines, or points. specifies the table in which the metadata is merged into. It defaults to sources polygons",
    ),
    pipeline: str = Option(None, help=PIPELINE_HELP),
    filter: str = Option(None, help="Filter applied to GIS file selection"),
    yes: bool = Option(
        False, "--yes", "-y", help="Skip the confirmation prompt where one is allowed"
    ),
    # Annotated, so that a caller passing none gets None rather than the Option
    # itself (`macrostrat run arizona ingest` calls this directly).
    start_after: Annotated[
        Optional[str],
        Option(
            "--start-after",
            help="Resume: skip the map folders up to and including this one, "
            "named by folder (MountFagan.gdb) or slug (arizona-mountfagan).",
        ),
    ] = None,
):
    """
    Ingest all maps from subdirectories within a parent folder.
    """
    db = get_database()
    parent = Path(data_path)
    staged_slugs = []
    if not parent.exists() or not parent.is_dir():
        raise ValueError(f"{data_path} is not a valid directory.")
    if pipeline not in (None, "gems"):  # before any map is ingested
        raise ValueError(f"Unknown --pipeline {pipeline!r}; the only one is `gems`.")

    region_dirs = sorted([p for p in parent.iterdir() if p.is_dir()])
    if start_after is not None:
        names = [(p.name, resolve_slug_from_path(prefix, p)[0]) for p in region_dirs]
        found = [i for i, n in enumerate(names) if start_after in n]
        if not found:
            raise ValueError(f"No map folder or slug '{start_after}' in {data_path}")
        region_dirs = region_dirs[found[0] + 1 :]
        print(f"Resuming after {start_after}: {len(region_dirs)} map(s) left")

    for region_path in region_dirs:
        slug, name, ext = resolve_slug_from_path(prefix, Path(region_path))
        print(f"Ingesting {slug} from {region_path}")
        gis_files, excluded_files = find_gis_files(Path(region_path), filter=filter)
        if not gis_files:
            raise ValueError(f"No GIS files found in {region_path}")

        print(f"Found {len(gis_files)} GIS file(s)")
        for path in gis_files:
            print(f"{path}")

        if excluded_files:
            print(f"Excluded {len(excluded_files)} file(s) due to filter:")
            for path in excluded_files:
                print(f"{path}")

        meta_path, ingest_pipeline = legend_source(region_path, gis_files, pipeline)
        ingest_results = ingest_map(
            slug,
            gis_files,
            pipeline=ingest_pipeline,
            if_exists="replace",
            meta_path=meta_path,
            merge_key=merge_key,
            meta_table=meta_table,
        )

        source_id = db.run_query(
            "SELECT source_id FROM maps.sources WHERE slug = :slug",
            dict(slug=slug),
        ).scalar()

        if source_id is None:
            raise RuntimeError(f"Could not find source for slug {slug}")

        # add metadata from AZ map scraper /Users processed_item_urls.csv
        sources_mapping = process_sources_metadata(slug, Path(region_path), parent)

        if sources_mapping is not None:
            db.run_sql(
                """
                UPDATE maps.sources
                SET name = :name,
                    scale = :scale,
                    ingested_by = :ingested_by,
                    url = :url,
                    ref_title = :ref_title,
                    authors = :authors,
                    ref_year = :ref_year,
                    ref_source = :ref_source,
                    isbn_doi = :isbn_doi,
                    license = :license,
                    keywords = :keywords,
                    language = :language,
                    description = :description
                WHERE source_id = :source_id
                """,
                dict(
                    name=sources_mapping["name"] or name,
                    scale="large",
                    ingested_by="macrostrat-admin",
                    source_id=source_id,
                    url=sources_mapping["url"],
                    ref_title=sources_mapping["ref_title"],
                    authors=sources_mapping["authors"],
                    ref_year=sources_mapping["ref_year"],
                    ref_source=sources_mapping["ref_source"],
                    isbn_doi=sources_mapping["isbn_doi"],
                    license=sources_mapping["license"],
                    keywords=sources_mapping["keywords"],  # array
                    language=sources_mapping["language"],
                    description=sources_mapping["description"],
                ),
            )

        else:
            db.run_sql(
                "UPDATE maps.sources SET name = :name, scale = :scale, ingested_by = :ingested_by WHERE source_id = :source_id",
                dict(
                    name=name,
                    scale="large",
                    ingested_by="macrostrat-admin",
                    source_id=source_id,
                ),
            )

        db.run_sql(
            """
            INSERT INTO maps_metadata.ingest_process (state, source_id, ingested_by, ingest_pipeline, comments, polygon_state, line_state, point_state)
            VALUES (:state, :source_id, :ingested_by, :ingest_pipeline, :comments, :polygon_state, :line_state, :point_state);
            """,
            dict(
                state=ingest_results["state"],
                source_id=source_id,
                ingested_by="macrostrat-admin",
                ingest_pipeline=ingest_results["ingest_pipeline"],
                comments=ingest_results["comments"],
                polygon_state=ingest_results["polygon_state"],
                line_state=ingest_results["line_state"],
                point_state=ingest_results["point_state"],
            ),
        )

        cmd_upload_dir(slug=slug, data_path=region_path, ext=ext)

        map_info = get_map_info(db, slug)
        _prepare_fields(map_info)
        create_bounds(db, map_info)

        print(
            f"\nFinished staging setup for {slug}. View map here: https://dev.macrostrat.org/maps/ingestion/{source_id}/ \n"
        )
    slug_list_path = parent / f"staged_slugs.txt"
    with open(slug_list_path, "w") as file:
        for slug in staged_slugs:
            file.write(slug + "\n")
