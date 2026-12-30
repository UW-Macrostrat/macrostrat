from macrostrat.database import Database

from ..database import sql_file
from ..utils import MapInfo


def make_lookup(db: Database, source: MapInfo):
    """Rebuild a map source's rows in `maps.lookup` and refresh its stats.

    Each polygon gets its unit, strat-name and lith matches, its best age and a
    colour for tiles.
    """
    refresh_lookup_table(db, source.id)

    update_source_stats(db, source.id)


def refresh_lookup_table(db: Database, source_id: int):
    """Rebuild this source's rows in `maps.lookup`.

    The delete and the insert share a transaction, so the source is never seen
    with no lookup rows: `run_sql` otherwise commits each statement on its own.
    """
    with db.transaction():
        db.run_sql(sql_file("build-lookup-table"), {"source_id": source_id})


def update_source_stats(db: Database, source_id: int):
    """Record the source's area and feature count from its polygons in `maps`."""
    db.run_sql(
        """
        WITH stats AS (
          SELECT
            round(sum(ST_Area(ST_MakeValid(geom)::geography)*0.000001)) area,
            count(*) features
          FROM maps.polygons
          WHERE source_id = :source_id
        )
        UPDATE maps.sources AS a
        SET area = s.area, features = s.features
        FROM stats AS s
        WHERE a.source_id = :source_id
        """,
        {"source_id": source_id},
    )
    # `display_scales` is v1 carto membership; shared-staging maps were never in it.
    db.run_sql(
        """
        UPDATE maps.sources
        SET display_scales = ARRAY[scale]
        WHERE source_id = :source_id
          AND primary_table IS NOT NULL
        """,
        {"source_id": source_id},
    )
