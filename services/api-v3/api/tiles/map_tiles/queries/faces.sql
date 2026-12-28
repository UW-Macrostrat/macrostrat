/* A tile of a compilation that has faces, drawn through them.

   `:layer_id` is the `map_layer` row of the compilation being drawn -- which one
   answers a request is decided before this runs, by `map_bounds.serving_source`
   (the multiscale hop for `carto`) in the route. No zoom logic lives here.

   Shape, and why (measured on the z6 Midwest tile that took 28 s):

   1. Faces say which maps win where. They are collected *per map* and clipped to
      the tile, so a map with forty sliver faces is one row and its polygons are
      fetched once. Member-level faces (a compilation with no content of its own)
      are skipped: they exist for attribution, not for drawing.
   2. Each map's content is resolved once (`content_of`: itself, or the mosaic
      holding its polygons).
   3. Polygons are fetched through the clipped faces (that is the index condition)
      and immediately clipped to the tile. Lines under a pixel and a half (on a
      512 px tile) are weeded. Polygons are not: nothing fills the hole a weeded
      polygon leaves (2026-11-03, the tile precision notebook in the workbench).
   4. Ownership: a polygon whose bounding box the map's face covers is inside it
      and needs nothing more. Only the ones straddling a face edge -- a few
      percent -- are clipped to the face. This happens *before* simplification
      on purpose: the clip leaves every polygon valid (0 of 19,553 invalid on the
      z6 tile measured), and `ST_Simplify` does not, so intersecting first is
      what lets the query carry no `ST_IsValid` / repair step at all.
   5. One simplification pass, in world coordinates at half a pixel; the encoding
      only snaps to its grid (`tile_layers.tile_geom` would simplify again, so it is
      not used). This is where the time was: a state-map
      polygon of 400k vertices is a few hundred inside one tile, and
      transforming and snapping the full thing cost 20 of the 28 seconds.
      Measured on that tile: 5.6 s and 1.7 MB before, 3.3 s and 0.7 MB now.
   6. Then the legend and the tile encoding, over what survives.

   Stages are MATERIALIZED CTEs on purpose: a subquery column referenced twice
   has its expression evaluated twice, and the geometry expressions here are the
   whole cost. The clip, though, is an `OFFSET 0` lateral subquery, not a stage of
   its own: a stored stage held full-resolution geometry with a copy of the face
   on every row, and wrote 2 GB of temp files on the z6 Missouri tile (2026-11-20). */
WITH tile AS (
    SELECT
      ST_TileEnvelope(:z, :x, :y) AS mercator_bbox,
      tile_layers.geographic_envelope(:x, :y, :z, 0.01) AS projected_bbox,
      -- Half a pixel on a 512 px tile (two units of the 2048 grid): the
      -- simplification tolerance; a full pixel read as jagged. A pixel and a
      -- half: the shortest line kept.
      360.0 / power(2, :z) / 1024 AS tolerance,
      360.0 / power(2, :z) / 341 AS weed
),
map_bounds AS MATERIALIZED (
  SELECT
    mf.map_id AS source_id,
    ST_UnaryUnion(ST_Collect(ST_ClipByBox2D(mf.geometry, tile.projected_bbox))) AS geometry
  FROM map_bounds_topology.map_face mf
  JOIN tile ON ST_Intersects(mf.geometry, tile.projected_bbox)
  WHERE mf.map_layer = :layer_id
    AND map_bounds.has_content(mf.map_id)
  GROUP BY mf.map_id
),
map_content AS MATERIALIZED (
  SELECT
    b.source_id,
    b.geometry,
    c.source_id AS content_id,
    c.footprint,
    cs.scale AS content_scale,
    -- A mosaic's member can state its own direction, else it has the mosaic's
    tile_layers.decoration_side(
      coalesce(nullif(ms.line_direction, 'unknown'), cs.line_direction)
    ) AS side
  FROM map_bounds b
  CROSS JOIN LATERAL map_bounds.content_of(b.source_id) c
  JOIN maps.sources ms
    ON ms.source_id = b.source_id
  JOIN maps.sources cs
    ON cs.source_id = c.source_id
   AND cs.scale = ANY(enum_range(NULL::maps.map_scale)::text[])
),
-- Units
unit_owned AS MATERIALIZED (
  SELECT
    p.map_id,
    b.source_id,
    ST_Simplify(
      CASE WHEN ST_Covers(b.geometry, ST_Envelope(c.geom)) THEN c.geom
           ELSE ST_Intersection(c.geom, b.geometry) END,
      (SELECT tolerance FROM tile)) AS geom
  FROM map_content b
  JOIN maps.polygons p
    ON p.source_id = b.content_id
   AND p.scale = CAST(b.content_scale AS maps.map_scale)
   AND ST_Intersects(p.geom, b.geometry)
  -- OFFSET 0 keeps the clip a subquery, so it runs once per polygon.
  CROSS JOIN LATERAL (
    SELECT ST_ClipByBox2D(p.geom, (SELECT projected_bbox FROM tile)) AS geom OFFSET 0
  ) c
  -- A mosaic member reads its holder's polygons through its own footprint.
  WHERE (b.footprint IS NULL OR ST_Contains(b.footprint, ST_PointOnSurface(p.geom)))
    AND c.geom IS NOT NULL AND NOT ST_IsEmpty(c.geom)
),
unit_features AS (
  SELECT
    u.map_id,
    u.source_id,
    l.*, -- legend info
    -- `detail=full`: the legend's text and reference (`map_tiles.Detail`).
    ST_Scale(ST_AsMVTGeom(
      ST_Transform(u.geom, 3857), (SELECT mercator_bbox FROM tile), 2048, 8, true
    ), 2, 2) AS geom
    ::detail_columns
  FROM unit_owned u
  JOIN maps.map_legend
    ON u.map_id = map_legend.map_id
  JOIN tile_layers.map_legend_info AS l
    ON l.legend_id = map_legend.legend_id
  ::detail_joins
),
-- Lines, the same way; a line needs no validity repair.
line_features AS (
  SELECT
    l.line_id,
    b.source_id,
    coalesce(l.descrip, '') AS descrip,
    coalesce(l.name, '') AS name,
    coalesce(l.direction, '') AS direction,
    coalesce(l.type, '') AS "type",
    b.side,
    ST_Scale(ST_AsMVTGeom(
      ST_Transform(ST_Simplify(
        CASE WHEN ST_Covers(b.geometry, ST_Envelope(c.geom)) THEN c.geom
             ELSE ST_Intersection(c.geom, b.geometry) END,
        (SELECT tolerance FROM tile)), 3857),
      (SELECT mercator_bbox FROM tile), 2048, 8, true
    ), 2, 2) AS geom
  FROM map_content b
  JOIN maps.lines l
    ON l.source_id = b.content_id
   AND l.scale = CAST(b.content_scale AS maps.map_scale)
   AND ST_Intersects(l.geom, b.geometry)
  CROSS JOIN LATERAL (
    SELECT ST_ClipByBox2D(l.geom, (SELECT projected_bbox FROM tile)) AS geom OFFSET 0
  ) c
  WHERE (b.footprint IS NULL OR ST_Contains(b.footprint, ST_PointOnSurface(l.geom)))
    AND c.geom IS NOT NULL AND NOT ST_IsEmpty(c.geom)
    AND ST_Length(c.geom) > (SELECT weed FROM tile)
), units_tile AS (
  SELECT ST_AsMVT(unit_features, 'units') AS units
  FROM unit_features
), lines_tile AS (
  SELECT ST_AsMVT(line_features, 'lines') AS lines
  FROM line_features
)
-- The tile, and the maps it was drawn from (`X-Macrostrat-Sources`), which
-- the cache stores beside it.
SELECT
  units || lines AS tile,
  (SELECT array_agg(source_id ORDER BY source_id) FROM map_bounds) AS sources
FROM units_tile, lines_tile;
