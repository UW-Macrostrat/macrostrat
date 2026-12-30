/* Zero and negative `orig_id`s are not source identifiers. */
UPDATE macrostrat.strat_concepts c
SET lexicon_id = l.id,
    source_id = CASE WHEN c.orig_id > 0 THEN c.orig_id::text END
FROM macrostrat.lexicons l
WHERE l.ref_id = c.ref_id
  AND c.lexicon_id IS NULL;

/* Fails if a concept cites a reference that no lexicon does. */
ALTER TABLE macrostrat.strat_concepts ALTER COLUMN lexicon_id SET NOT NULL;
