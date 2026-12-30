
INSERT INTO macrostrat.strat_concepts (concept_id, orig_id, name, b_int, t_int, url, ref_id, lexicon_id)
SELECT DISTINCT (concept_id) concept_id, -1, 'Placeholder - concept not in meta table', 132, 1, '', 1,
  (SELECT id FROM macrostrat.lexicons WHERE slug = 'cosuna')
FROM macrostrat.strat_names
WHERE concept_id NOT IN (SELECT concept_id FROM macrostrat.strat_concepts);
