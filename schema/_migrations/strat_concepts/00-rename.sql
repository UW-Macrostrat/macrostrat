/* Foreign keys and the `macrostrat_api` views follow the rename. */
ALTER TABLE macrostrat.strat_names_meta RENAME TO strat_concepts;

ALTER TABLE macrostrat.strat_concepts
  ALTER COLUMN orig_id SET DEFAULT 0,
  ADD COLUMN lexicon_id integer,
  ADD COLUMN source_id text,
  ADD COLUMN defers_to integer
    CONSTRAINT strat_concepts_defers_to_fk REFERENCES macrostrat.strat_concepts(concept_id),
  ADD CONSTRAINT strat_concepts_defers_to_other CHECK (defers_to != concept_id),
  ADD CONSTRAINT strat_concepts_source_key UNIQUE (lexicon_id, source_id);

CREATE INDEX strat_concepts_defers_to_idx ON macrostrat.strat_concepts (defers_to);
