/* Foreign keys and the `macrostrat_api` views follow the rename. */
ALTER TABLE macrostrat.strat_names_meta RENAME TO rock_concepts;

ALTER TABLE macrostrat.rock_concepts
  ALTER COLUMN orig_id SET DEFAULT 0,
  ADD COLUMN lexicon_id integer,
  ADD COLUMN source_id text,
  ADD COLUMN defers_to integer
    CONSTRAINT rock_concepts_defers_to_fk REFERENCES macrostrat.rock_concepts(concept_id),
  ADD CONSTRAINT rock_concepts_defers_to_other CHECK (defers_to != concept_id),
  ADD CONSTRAINT rock_concepts_source_key UNIQUE (lexicon_id, source_id);

CREATE INDEX rock_concepts_defers_to_idx ON macrostrat.rock_concepts (defers_to);
