"""Tests for the date `finalize` records.

Run against ``test_db_base``, which commits, in a template copy.
"""

from datetime import datetime, timezone

import pytest

from macrostrat.database import Database
from macrostrat.database.utils import template_database
from macrostrat.map_integration import process
from macrostrat.map_integration.utils.map_info import MapInfo

EARLIER = datetime(2020, 1, 1, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def db(test_db_base):
    with template_database(test_db_base, close_source_connections=True) as engine:
        yield Database(engine)


@pytest.fixture
def finalize(db, monkeypatch):
    """Finalize a map that starts in the given state; return its row."""
    monkeypatch.setattr(process, "get_database", lambda: db)

    def _finalize(source_id, is_finalized, date_finalized):
        slug = f"test-finalize-{source_id}"
        db.run_sql(
            """
            INSERT INTO maps.sources
              (source_id, slug, name, scale, status_code, is_finalized, date_finalized)
            VALUES (:source_id, :slug, 'Finalize test map', 'large', 'active', :is_finalized, :date)
            """,
            dict(
                source_id=source_id,
                slug=slug,
                is_finalized=is_finalized,
                date=date_finalized,
            ),
            raise_errors=True,
        )
        db.run_sql(
            """
            INSERT INTO maps.polygons (source_id, scale, geom)
            VALUES (:source_id, 'large',
              ST_GeomFromText('POLYGON((0 0, 0 1, 1 1, 1 0, 0 0))', 4326))
            """,
            dict(source_id=source_id),
            raise_errors=True,
        )
        db.session.commit()
        process.finalize_one(MapInfo(id=source_id, slug=slug))
        return db.run_query(
            "SELECT is_finalized, date_finalized FROM maps.sources"
            " WHERE source_id = :source_id",
            dict(source_id=source_id),
        ).one()

    return _finalize


def test_first_finalize_records_date(finalize):
    row = finalize(999101, False, None)
    assert row.is_finalized
    assert row.date_finalized is not None


def test_existing_date_is_kept(finalize):
    row = finalize(999102, False, EARLIER)
    assert row.is_finalized
    assert row.date_finalized == EARLIER


def test_undated_finalized_map_stays_undated(finalize):
    row = finalize(999103, True, None)
    assert row.is_finalized
    assert row.date_finalized is None
