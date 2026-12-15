from pathlib import Path

from rich.console import Console
from rich.progress import Progress
from sqlalchemy import text

from macrostrat.database import run_sql
from macrostrat.utils import relative_path

query_file = Path(relative_path(__file__, "sql", "carto-plate-index-cache.sql"))

console = Console()


def build_carto_plate_index(db):
    """Build a representation of the Carto map layers, split by plate polygons"""
    for scale in ["tiny", "small", "medium"]:
        build_carto_plate_index_for_scale(db, scale)


def build_carto_plate_index_for_scale(db, scale):
    """Build a representation of the Carto map layers, split by plate polygons"""
    count = db.run_query(
        "SELECT COUNT(*) FROM carto.polygons WHERE scale = :scale", dict(scale=scale)
    ).scalar()
    console.print(f"Carto layer contains {count} polygons at scale {scale}")

    chunk_size = 1000
    query = text(query_file.read_text())

    with Progress() as progress:
        task = progress.add_task(
            f"Building Carto plate cache for scale {scale}", total=count
        )

        last_id = -1
        while last_id is not None:
            last_id = db.session.execute(
                query, params=dict(last_row=last_id, chunk_size=chunk_size, scale=scale)
            ).scalar()
            db.session.commit()
            progress.update(task, advance=chunk_size)

    console.print("Done!")


COLUMNS_DATASET = "macrostrat_columns"


def load_macrostrat_columns(db):
    """Replace Corelle's `macrostrat_columns` features with active columns, and re-cache."""
    from corelle.engine.query import get_sql

    load = text(
        Path(relative_path(__file__, "sql", "load-macrostrat-columns.sql")).read_text()
    )
    params = dict(dataset_id=COLUMNS_DATASET)
    with db.engine.begin() as conn:
        conn.execute(
            text("DELETE FROM corelle.feature WHERE dataset_id = :dataset_id"), params
        )
        count = conn.execute(load, params).rowcount
        console.print(f"Loaded {count} columns; caching them for each model")
        conn.execute(get_sql("cache-feature-dataset"), params)
    console.print("Done!")


fixtures = Path(relative_path(__file__, "fixtures"))


def create_corelle_fixtures(db):
    db.run_fixtures(fixtures)
