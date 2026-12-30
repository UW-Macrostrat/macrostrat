"""Tests for the counts the homepage shows: polygons per map, their total in API v2's
`/stats`, and legend items in `macrostrat_api.legend`.

Run against ``test_db_base``, which commits, in a template copy.
"""

import re
from pathlib import Path

import pytest

from macrostrat.database import Database
from macrostrat.database.utils import template_database
from macrostrat.map_integration.process.lookup import update_source_stats

REPO = Path(__file__).parents[3]

MEMBERS = (999301, 999302)
MATERIALIZED = 999303
UNFINALIZED = 999304


@pytest.fixture(scope="module")
def db(test_db_base):
    with template_database(test_db_base, close_source_connections=True) as engine:
        _db = Database(engine)

        def run(sql, **params):
            _db.run_sql(sql, params, raise_errors=True)

        for source_id in (*MEMBERS, MATERIALIZED, UNFINALIZED):
            run(
                """
                INSERT INTO maps.sources (source_id, slug, scale, is_finalized)
                VALUES (:id, 'test-counts-' || :id_text, 'large', :finalized)
                """,
                id=source_id,
                id_text=str(source_id),
                finalized=source_id != UNFINALIZED,
            )
        for source_id, n in zip((*MEMBERS, MATERIALIZED, UNFINALIZED), (2, 3, 5, 7)):
            run(
                """
                INSERT INTO maps.polygons (source_id, scale, geom)
                SELECT :id, 'large', ST_Multi(ST_MakeEnvelope(i, 0, i + 1, 1, 4326))
                FROM generate_series(1, :n) i
                """,
                id=source_id,
                n=n,
            )
        run(
            "INSERT INTO map_bounds.compilation (source_id) VALUES (:id)"
            " ON CONFLICT DO NOTHING",
            id=MATERIALIZED,
        )
        for member in MEMBERS:
            run(
                "INSERT INTO map_bounds.compilation_member (compilation_id, member_id)"
                " VALUES (:compilation, :member)",
                compilation=MATERIALIZED,
                member=member,
            )
        _db.session.commit()
        yield _db


def _stats_total(db):
    """The polygon total as `/stats` computes it, read out of the route."""
    route = (REPO / "services" / "api-v2" / "v2" / "stats.ts").read_text()
    cte = re.search(r"WITH map_totals AS \(.*?\n    \)\n", route, re.S).group(0)
    return db.run_query(cte + " SELECT t_polys FROM map_totals").scalar()


def test_counts_and_total(db):
    before = _stats_total(db)
    for source_id in (*MEMBERS, MATERIALIZED, UNFINALIZED):
        update_source_stats(db, source_id)
    db.session.commit()

    row = db.run_query(
        "SELECT features, area, display_scales FROM maps.sources WHERE source_id = :id",
        dict(id=MEMBERS[1]),
    ).one()
    assert row.features == 3
    assert row.area > 0
    # No staging table of its own: v1 carto must not pick it up.
    assert row.display_scales is None

    # The members' 2 + 3; neither the compilation's copies nor the unfinalized map.
    assert _stats_total(db) - before == 5


def test_legend_keeps_items_without_lithologies(db):
    legend_id = db.run_query(
        "INSERT INTO maps.legend (source_id, name) VALUES (:id, 'Unmatched')"
        " RETURNING legend_id",
        dict(id=MEMBERS[0]),
    ).scalar()
    db.session.commit()
    row = db.run_query(
        "SELECT name, liths FROM macrostrat_api.legend WHERE legend_id = :id",
        dict(id=legend_id),
    ).one()
    assert row.name == "Unmatched"
    assert row.liths == []
