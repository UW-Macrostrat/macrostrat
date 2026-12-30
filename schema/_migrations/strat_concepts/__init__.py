"""Rename `strat_names_meta` to `strat_concepts` and give each concept a lexicon."""

from pathlib import Path

from macrostrat.database import Database
from macrostrat.schema_management import Migration

_HERE = Path(__file__).parent
_LEXICONS = _HERE.parents[1] / "_definitions" / "lexicons.sql"


def _concepts_table_exists(db: Database) -> bool:
    """The table is present under either name."""
    return db.run_query(
        """
        SELECT coalesce(
          to_regclass('macrostrat.strat_concepts'),
          to_regclass('macrostrat.strat_names_meta')
        ) IS NOT NULL
        """
    ).scalar()


def _every_concept_has_a_lexicon(db: Database) -> bool:
    """`lexicon_id` is required, which is the last step."""
    return db.run_query(
        """
        SELECT EXISTS (
          SELECT 1 FROM pg_attribute
          WHERE attrelid = to_regclass('macrostrat.strat_concepts')
            AND attname = 'lexicon_id' AND attnotnull
        )
        """
    ).scalar()


class StratConceptsMigration(Migration):
    name = "strat-concepts"
    subsystem = "lexicons"
    description = """
    Rename `macrostrat.strat_names_meta` to `strat_concepts`, leave a view under
    the old name, and record which lexicon each concept comes from.

    Run before `schema apply`: a plan reads the rename as a dropped table.
    """
    readiness_state = "alpha"

    preconditions = [_concepts_table_exists]
    postconditions = [_every_concept_has_a_lexicon]

    # The lexicons definition needs the renamed table; the backfill needs both.
    fixtures = [_HERE / "00-rename.sql", _LEXICONS, _HERE / "01-backfill.sql"]
