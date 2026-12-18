-- Active columns with a footprint, as Corelle features. Properties follow
-- `/api/v2/columns?format=geojson_bare`, which earlier copies were loaded from.
INSERT INTO corelle.feature (dataset_id, properties, geometry)
SELECT
  :dataset_id,
  jsonb_build_object(
    'col_id', c.id,
    'col_name', c.col_name,
    'col_group', g.col_group_long,
    'col_group_id', g.id,
    'group_col_id', c.col,
    'col_area', round(c.col_area::numeric, 1),
    'project_id', c.project_id
  ),
  ST_SetSRID(a.col_area, 4326)
FROM macrostrat.cols c
JOIN macrostrat.col_areas a
  ON a.col_id = c.id
LEFT JOIN macrostrat.col_groups g
  ON g.id = c.col_group_id
WHERE c.status_code = 'active'
  AND a.col_area IS NOT NULL;
