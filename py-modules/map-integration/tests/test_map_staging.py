from contextlib import contextmanager
from pathlib import Path

import geopandas as G
import pytest
from psycopg.sql import Identifier
from shapely.geometry import box

from macrostrat.core.database import database_context
from macrostrat.database import Database
from macrostrat.database.utils import template_database
from macrostrat.map_integration.commands.ingest import ingest_map
from macrostrat.map_integration.commands.prepare_fields import _prepare_fields
from macrostrat.map_integration.process.geometry import create_bounds
from macrostrat.map_integration.utils.ingestion_utils import find_gis_files
from macrostrat.map_integration.utils.map_info import get_map_info
from macrostrat.map_utils.slugs import slugify, staging_table


# Override the test database fixture to use the full database with maps tables.
@pytest.fixture(scope="session")
def test_db(test_db_base):
    """A test database session. Some of the elements in this
    module need transaction scope so we need to use a template database for isolation.
    """
    with template_database(
        test_db_base.engine.url, close_source_connections=True
    ) as engine:
        db = Database(engine)
        with database_context(db):
            yield db


def test_maps_tables_exist(test_db):
    """Test that the tables exist in the database."""
    db = test_db

    for table in ["polygons", "lines", "points"]:
        res = db.run_query(
            "SELECT * FROM {table}", dict(table=Identifier("maps", table))
        ).all()
        assert len(res) == 0


def test_get_database(test_db):
    from macrostrat.core.database import db_ctx

    db = test_db

    db_ctx.set(db)
    from macrostrat.map_integration.database import get_database

    db1 = get_database()
    assert db1 is db


__fixtures__ = Path(__file__).parent / "fixtures" / "maps"

from shutil import unpack_archive
from tempfile import TemporaryDirectory

japan_map_files = (__fixtures__).glob("*.zip")

ARCHIVE_SUFFIXES = (".zip", ".tar.gz", ".tar.bz2", ".tgz")


@contextmanager
def extracted_path(path: Path):
    """If needed, unzips test data to temporary directories for working with on import"""
    # Unzip the files to temporary directories, and yield temporary paths
    if path.is_file() and path.suffix in ARCHIVE_SUFFIXES:
        with TemporaryDirectory() as tmpdir:
            unpack_archive(path, tmpdir)
            yield Path(tmpdir)
    else:
        yield path


# Reads the source files with `ogrinfo`
@pytest.mark.requires_gdal
@pytest.mark.parametrize("region_path", japan_map_files)
def test_map_staging(test_db, region_path):
    """
    Ingest a map, update metadata, prepare fields, and build geometries.
    """
    db = test_db
    slug = f"test-{slugify(region_path.stem)}"
    name = region_path.stem
    data_path = region_path
    print(f"\n🚀 Ingesting map for region: {name} at {data_path}")

    with extracted_path(data_path) as data_path:
        gis_files, excluded_files = find_gis_files(data_path)
        assert gis_files, f"No GIS files found for {region_path}"

        for path in gis_files:
            print(f"  ✓ {path}")

        # Ingest
        ingest_map(slug, gis_files, if_exists="replace")

    source_id = db.run_query(
        "SELECT source_id FROM maps.sources WHERE slug = :slug",
        dict(slug=slug),
    ).scalar()

    if source_id is None:
        raise RuntimeError(f"Could not find source for slug {slug}")

    if name:
        db.run_sql(
            "UPDATE maps.sources SET name = :name WHERE source_id = :source_id",
            dict(name=name, source_id=source_id),
        )

    db.run_sql(
        "UPDATE maps.sources SET scale = :scale WHERE source_id = :source_id",
        dict(scale="large", source_id=source_id),
    )

    db.run_sql(
        """
        INSERT INTO maps_metadata.ingest_process (state, source_id)
        VALUES (:state, :source_id);
        """,
        dict(state="ingested", source_id=source_id),
    )

    map_info = get_map_info(db, slug)
    _prepare_fields(map_info)
    # Before the insert, the boundary comes from the staging table.
    assert create_bounds(db, map_info)

    # Metadata assertions
    row = db.run_query(
        "SELECT name, scale FROM maps.sources WHERE source_id = :source_id",
        dict(source_id=source_id),
    ).fetchone()
    assert row is not None
    assert row.name == name
    assert row.scale == "large"

    # Ingest process assertions
    ingest_process = db.run_query(
        "SELECT source_id, state FROM maps_metadata.ingest_process WHERE source_id = :source_id",
        dict(source_id=source_id),
    ).fetchone()
    assert ingest_process is not None
    assert ingest_process.state == "ingested"

    # Data exists
    count = db.run_query(
        f"SELECT COUNT(*) FROM sources.{staging_table(slug, 'polygons')}"
    ).scalar()
    assert count > 0

    bounds = db.run_query(
        """
        SELECT a.geometry IS NOT NULL AS has_bounds, s.web_geom IS NOT NULL AS has_web_geom
        FROM maps.sources s
        LEFT JOIN map_bounds.map_area a ON a.id = s.source_id
        WHERE s.source_id = :source_id
        """,
        dict(source_id=source_id),
    ).one()
    assert bounds.has_bounds
    assert bounds.has_web_geom

    print(f"✅ {region_path.name} passed the map ingestion staging test suite!\n")


@pytest.mark.requires_gdal
def test_long_slugs_are_staged_separately(test_db, tmp_path):
    """A slug over 41 characters failed at the spatial index, whose name was
    too long for Postgres."""
    base = "test-a-slug-that-is-much-too-long-for-a-spatial-index-name"
    for n, slug in enumerate((f"{base}-a", f"{base}-b"), start=1):
        path = tmp_path / f"{n}.geojson"
        G.GeoDataFrame(
            {"name": ["unit"] * n}, geometry=[box(0, 0, 1, 1)] * n, crs=4326
        ).to_file(path, driver="GeoJSON")
        ingest_map(slug, [path], if_exists="replace")

    for n, slug in enumerate((f"{base}-a", f"{base}-b"), start=1):
        table = staging_table(slug, "polygons")
        recorded = test_db.run_query(
            "SELECT primary_table FROM maps.sources WHERE slug = :slug",
            dict(slug=slug),
        ).scalar()
        assert recorded == table
        count = test_db.run_query(
            "SELECT count(*) FROM {table}", dict(table=Identifier("sources", table))
        ).scalar()
        assert count == n
