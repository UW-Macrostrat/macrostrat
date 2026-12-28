
CREATE SCHEMA maps;


/** Which of a legend entry's text fields a stratigraphic name was found in.

  Evidence, not bookkeeping. A name in `strat_name` or `name` *is* this unit; a
  name in `descrip` is a *mention*, and descriptions name correlative, overlying
  and bounding units as readily as their own. Declared in strength order, so
  `min(match_field)` is the strongest evidence for a match.
*/
CREATE TYPE maps.strat_name_match_field AS ENUM (
    'strat_name',
    'name',
    'descrip',
    'comments'
);

CREATE TYPE maps.map_scale AS ENUM (
    'tiny',
    'small',
    'medium',
    'large'
);

CREATE FUNCTION maps.lines_geom_is_valid(geom public.geometry) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
  SELECT ST_IsValid(geom) AND ST_GeometryType(geom) IN ('ST_LineString', 'ST_MultiLineString');
$$;

CREATE FUNCTION maps.polygons_geom_is_valid(geom public.geometry) RETURNS boolean
    LANGUAGE sql IMMUTABLE
    AS $$
  SELECT ST_IsValid(geom) AND ST_GeometryType(geom) IN ('ST_Polygon', 'ST_MultiPolygon');
$$;
SET default_tablespace = '';

CREATE TABLE maps.sources (
  source_id serial PRIMARY KEY,
  name character varying(255),
  primary_table character varying(255),
  url character varying(255),
  ref_title text,
  authors character varying(255),
  ref_year text,
  ref_source character varying(255),
  ref_compilation text,
  isbn_doi character varying(100),
  scale character varying(20),
  primary_line_table character varying(50),
  license character varying(100),
  features integer,
  area integer,
  priority boolean DEFAULT false,
  rgeom public.geometry,
  display_scales text[],
  web_geom public.geometry,
  new_priority integer DEFAULT 0,
  status_code text DEFAULT 'active'::text,
  slug text NOT NULL UNIQUE,
  raster_url text,
  scale_denominator integer,
  is_finalized boolean DEFAULT false,
  lines_oriented boolean,
  date_finalized timestamp with time zone,
  ingested_by text,
  keywords text[],
  language text,
  description character varying,
  superseded_by integer REFERENCES maps.sources(source_id),
  is_served boolean NOT NULL DEFAULT true,
  feature_url_template text
    CONSTRAINT sources_feature_url_template_has_orig_id
    CHECK (strpos(feature_url_template, '{orig_id}') > 0),
  line_direction text NOT NULL DEFAULT 'unknown'
    CONSTRAINT sources_line_direction_valid
    CHECK (line_direction IN ('unknown', 'unreliable', 'left-hand', 'right-hand')),
  CONSTRAINT sources_not_self_superseding CHECK (superseded_by <> source_id),
  -- Kebab-case; table names derive from it with underscores (map_utils.slugs)
  CONSTRAINT sources_slug_kebab CHECK (slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$')
);

CREATE INDEX sources_superseded_by_idx ON maps.sources USING btree (superseded_by);

COMMENT ON COLUMN maps.sources.slug IS 'Unique identifier for each Macrostrat source';

COMMENT ON COLUMN maps.sources.line_direction IS
  'Side of its lines, relative to digitizing direction, that one-sided decorations '
  '(thrust teeth) fall on; unreliable where the map is inconsistent';

COMMENT ON COLUMN maps.sources.is_served IS
  'Whether this source may be requested by name (tiles, API). A source that is '
  'not served still resolves inside every compilation it belongs to; a '
  'compilation that is not served exists to build others -- no faces are solved '
  'for it and it is skipped when naming the member a face belongs to. Authored.';

COMMENT ON COLUMN maps.sources.feature_url_template IS
  'A link to each feature''s own record at its publisher: `{orig_id}` is '
  'replaced by the feature''s `orig_id`. NULL where the publisher has none.';

COMMENT ON COLUMN maps.sources.superseded_by IS
  'The map that replaces this one, where a better product covers the same '
  'ground -- SGMC by NGS, our Alaska compilation by NGS''s. `WHERE '
  'superseded_by IS NULL` is the set of maps that should still be used. '
  'Functional by nature (a map has at most one successor), which is why it is a '
  'column rather than a relation table; where no single map replaces an old one '
  'the successor is a compilation, which is a map. Distinct from status_code: a '
  'superseded map is not obsolete, it remains a real unit of work, citable and '
  'browsable, and only stops contributing to assembly. Advisory, not enforced: '
  'it is checked where membership is authored, and an existing edge stands until '
  'somebody withdraws it.';

COMMENT ON COLUMN maps.sources.ref_compilation IS
  'Published compilation or programme this map was produced under -- NGS, SGMC, '
  'IODP. Bibliographic, like the other ref_ fields, and distinct from '
  'map_bounds.compilation_member, which records what a map is assembled from. '
  'Free text and single-valued on purpose: a placeholder until organizations and '
  'projects are modelled properly, kept deliberately too small to grow into them.';

CREATE SEQUENCE maps.line_ids
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

/** How well a line's position is known; sets the stroke of an exposed line. */
CREATE TABLE maps.location_certainty (
  id text PRIMARY KEY,
  rank integer NOT NULL UNIQUE,
  description text NOT NULL
);

INSERT INTO maps.location_certainty (id, rank, description) VALUES
  ('accurate', 0, 'Located where drawn; a solid line.'),
  ('approximate', 1, 'Approximately located; long dashes.'),
  ('inferred', 2, 'Inferred; short dashes.')
ON CONFLICT (id) DO NOTHING;

/** One table for every scale; see `maps.polygons` below for the design. */
CREATE TABLE maps.lines (
    line_id integer DEFAULT nextval('maps.line_ids'::regclass) NOT NULL,
    orig_id text,
    source_id integer,
    name character varying(255),
    type_legacy character varying(100),
    direction_legacy character varying(40),
    descrip text,
    geom public.geometry(Geometry,4326) NOT NULL,
    type character varying(100),
    direction character varying(40),
    scale maps.map_scale NOT NULL,
    -- Columns added to deal with line uncertainty
    location_certainty text REFERENCES maps.location_certainty(id),
    covered boolean,
    questionable boolean,
    uncertainty_width numeric
    CONSTRAINT lines_uncertainty_width_positive CHECK (uncertainty_width > 0),
    CONSTRAINT maps_lines_geom_check CHECK (maps.lines_geom_is_valid(geom)),
    CONSTRAINT lines_pkey PRIMARY KEY (line_id)
);

ALTER SEQUENCE maps.line_ids OWNED BY maps.lines.line_id;
ALTER TABLE maps.lines SET (
  autovacuum_vacuum_scale_factor = 0.02,
  autovacuum_analyze_scale_factor = 0.01
);
ALTER TABLE maps.lines ALTER COLUMN source_id SET STATISTICS 1000;

COMMENT ON COLUMN maps.lines.location_certainty IS 'Accuracy of the line''s position';
COMMENT ON COLUMN maps.lines.covered IS
  'Concealed by younger material or water, however well located';
COMMENT ON COLUMN maps.lines.questionable IS
  'Whether the line is known to be questionable, usually drawn with question marks; separate from location certainty';
COMMENT ON COLUMN maps.lines.uncertainty_width IS
  'Full width in meters of the zone the line may lie in (twice the GeMS half-width); null where unknown';
SET default_table_access_method = heap;

/** TODO: make this sequence a bit more generic */
CREATE SEQUENCE maps.legend_legend_id_seq
  AS integer
  START WITH 1
  INCREMENT BY 1
  NO MINVALUE
  NO MAXVALUE
  CACHE 1;

CREATE TABLE maps.legend (
    legend_id integer DEFAULT nextval('maps.legend_legend_id_seq'::regclass) PRIMARY KEY,
    source_id integer NOT NULL REFERENCES maps.sources(source_id),
    name text,
    strat_name text,
    age text,
    lith text,
    descrip text,
    comments text,
    b_interval integer,
    t_interval integer,
    best_age_bottom numeric,
    best_age_top numeric,
    color text,
    source_color text
      CONSTRAINT legend_source_color_hex CHECK (source_color ~ '^#[0-9a-f]{6}$'),
    source_pattern text,
    unit_ids integer[],
    concept_ids integer[],
    strat_name_ids integer[],
    strat_name_children integer[],
    lith_ids integer[],
    lith_types text[],
    lith_classes text[],
    all_lith_ids integer[],
    all_lith_types text[],
    all_lith_classes text[],
    area numeric,
    tiny_area numeric,
    small_area numeric,
    medium_area numeric,
    large_area numeric
);

-- Not sure if this is necessary, but it seems like a good idea to link the sequence to the table column
ALTER SEQUENCE maps.legend_legend_id_seq OWNED BY maps.legend.legend_id;

COMMENT ON COLUMN maps.legend.color IS
  'Display color derived from the unit''s age; see source_color for the published one';
-- Published fills don't define a unit: keying on them would change existing legend_ids.
COMMENT ON COLUMN maps.legend.source_color IS
  'The published fill color, where all of the unit''s polygons agree';
COMMENT ON COLUMN maps.legend.source_pattern IS
  'The published fill pattern (fgdc:670), where all of the unit''s polygons agree';

CREATE TABLE maps.legend_liths (
    legend_id integer NOT NULL,
    lith_id integer NOT NULL,
    basis_col text NOT NULL,
    proportion text REFERENCES macrostrat.lith_proportion(id)
);

COMMENT ON COLUMN maps.legend_liths.proportion IS
  'Share of the unit this lithology makes up; null where the legend does not say';

CREATE SEQUENCE maps.map_ids
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

/** Every mapped polygon, at every scale, in one table.

  `scale` is a real cartographic property that nearly every query filters on,
  and it stays that way; it is simply no longer the physical layout. The table
  was `PARTITION BY LIST (scale)` until the `maps-polygons-flat` migration, which
  cost it a primary key on `map_id` (a partition key must be in every unique
  constraint) and so any foreign key to a polygon. The pruning partitioning
  bought is kept by the `(scale, geom)` index below, and the heap clustering it
  enforced is kept by convention and by maintenance -- see the cluster index.

  The design and its measurements are in the workbench vault,
  `Design/Map polygon partitioning`. The former partitions survive as the
  writable views `maps.polygons_<scale>` (`02-views.sql`).
*/
CREATE TABLE maps.polygons (
    map_id integer DEFAULT nextval('maps.map_ids'::regclass) NOT NULL,
    orig_id text,
    source_id integer NOT NULL,
    name text,
    strat_name text,
    age character varying(255),
    lith text,
    descrip text,
    comments text,
    t_interval integer,
    b_interval integer,
    geom public.geometry(Geometry,4326) NOT NULL,
    scale maps.map_scale NOT NULL,
    source_color text
      CONSTRAINT polygons_source_color_hex CHECK (source_color ~ '^#[0-9a-f]{6}$'),
    source_pattern text,
    CONSTRAINT maps_polygons_geom_check CHECK (maps.polygons_geom_is_valid(geom)),
    CONSTRAINT maps_polygons_pkey PRIMARY KEY (map_id)
);

ALTER SEQUENCE maps.map_ids OWNED BY maps.polygons.map_id;

/* One heap where there were four: autovacuum's default 20 percent threshold would
   let a re-ingested map's dead rows sit until half a million accumulate. Vacuum
   and analyze after about one map's worth instead. `source_id` spans a thousand
   maps, so the default 100 most-common values miss most of them. */
ALTER TABLE maps.polygons SET (
  autovacuum_vacuum_scale_factor = 0.02,
  autovacuum_analyze_scale_factor = 0.01
);
ALTER TABLE maps.polygons ALTER COLUMN source_id SET STATISTICS 1000;

COMMENT ON COLUMN maps.polygons.source_color IS
  'Fill color as published by the map''s author';
COMMENT ON COLUMN maps.polygons.source_pattern IS
  'Fill pattern as published, as a symbol id (fgdc:670)';

GRANT USAGE ON SCHEMA maps TO web_admin;
GRANT SELECT ON TABLE maps.sources TO web_admin;

CREATE TABLE maps.points (
    source_id integer NOT NULL,
    strike integer,
    dip integer,
    dip_dir integer,
    point_type character varying(100),
    certainty character varying(100),
    comments text,
    geom public.geometry(Geometry,4326),
    point_id integer NOT NULL,
    orig_id text,
    CONSTRAINT dip_lt_90 CHECK ((dip <= 90)),
    CONSTRAINT dip_positive CHECK ((dip >= 0)),
    CONSTRAINT direction_lt_360 CHECK ((dip_dir <= 360)),
    CONSTRAINT direction_positive CHECK ((dip_dir >= 0)),
    CONSTRAINT enforce_point_geom CHECK (public.st_isvalid(geom)),
    CONSTRAINT strike_lt_360 CHECK ((strike <= 360)),
    CONSTRAINT strike_positive CHECK ((strike >= 0))
);

/** Hand-made additions and removals layered over the derived strat-name and unit
  matches for a polygon.

  `map_id` deliberately carries **no** foreign key, although `maps.polygons` now
  has a key it could reference. `maps.polygons.map_id` is regenerated when a
  source is re-ingested, so a cascading reference would delete this curation
  with the polygons it was made against, and a plain one would stop re-ingestion.
  The durable key is `(source_id, orig_id)`, which is what re-ingestion
  preserves; rekeying to it is the real repair, and is tracked separately.
*/
CREATE TABLE maps.manual_matches (
    match_id integer NOT NULL,
    map_id integer NOT NULL,
    strat_name_id integer,
    unit_id integer,
    addition boolean DEFAULT false,
    removal boolean DEFAULT false,
    type character varying(20),
    CONSTRAINT manual_matches_pkey PRIMARY KEY (match_id),
    CONSTRAINT manual_matches_unit_fk FOREIGN KEY (unit_id)
      REFERENCES macrostrat.units(id)
);

-- 53 of 21,711 rows point at strat names that no longer exist. `NOT VALID`
-- stops new ones without asserting the past is clean, the way
-- `strat_tree_refs_fk` already does.
ALTER TABLE maps.manual_matches ADD CONSTRAINT manual_matches_strat_name_fk
    FOREIGN KEY (strat_name_id) REFERENCES macrostrat.strat_names(id) NOT VALID;

CREATE SEQUENCE maps.manual_matches_match_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE maps.manual_matches_match_id_seq OWNED BY maps.manual_matches.match_id;

/** Which legend entry each polygon shows. Derived by ingestion and by
  `materialize`, so a polygon takes its row with it when it goes. The reference
  is `NOT VALID`: it was unenforceable while `maps.polygons` was partitioned and
  orphans accumulated, which `VALIDATE CONSTRAINT` asserts away once they are
  cleared. */
CREATE TABLE maps.map_legend (
  -- no cascade delete on legend_id link prevents orphaned polygons if a legend entry is deleted
  legend_id integer NOT NULL REFERENCES maps.legend(legend_id),
  map_id integer NOT NULL,
  UNIQUE (legend_id, map_id) -- not null, unique constraints ~ primary key
);

ALTER TABLE maps.map_legend ADD CONSTRAINT map_legend_map_id_fkey
  FOREIGN KEY (map_id) REFERENCES maps.polygons (map_id) ON DELETE CASCADE NOT VALID;

CREATE INDEX map_legend_legend_id_idx ON maps.map_legend USING btree (legend_id);
CREATE INDEX map_legend_map_id_idx ON maps.map_legend USING btree (map_id);

CREATE TABLE maps.map_liths (
    map_id integer NOT NULL,
    lith_id integer NOT NULL,
    basis_col character varying(50)
);

-- `NOT VALID` for the same reason as `map_legend_map_id_fkey`.
ALTER TABLE maps.map_liths ADD CONSTRAINT map_liths_map_id_fkey
  FOREIGN KEY (map_id) REFERENCES maps.polygons (map_id) ON DELETE CASCADE NOT VALID;

/** Stratigraphic names matched to map legend entries.

  The grain is the legend entry, because that is where the judgment is made: one
  row per (legend entry, name, field the name was found in). The polygon fan-out
  is derived through `maps.map_legend` into `maps.map_strat_names`, not stored
  twice over.

  It replaces a single `basis_col varchar(50)` that packed four independent facts
  into one string -- the text field, which pair of pre-normalized columns was
  compared, whether space was buffered, whether time was fuzzed -- and could
  record neither when a match was made nor whether the rank agreed.
*/
/** How the place corroborates a name match, strongest first.

  The progression `macrostrat.match-utils` uses for SGP, translated from a point
  to a legend entry's polygons. It is a second axis beside `match_field`: that
  says how strongly the text asserted the name, this says how strongly the
  ground agrees.

  Measured on SGMC: 35.0% of matches reach `column_unit`, 2.9% `adjacent_column`,
  61.8% `footprint`, 0.3% `none`. Agreement with the twelve-pass SQL pipeline
  falls monotonically down the scale -- 77.9%, 63.0%, 43.2%, 0% -- so it is a
  usable confidence ordering.

  It does *not* separate a description's mentions from a curated name, and is not
  used to try: `descrip` matches reach `column_unit` 30.1% of the time against
  `strat_name`'s 35.1%. A description reading "may include ... Montoya Dolomite"
  names a unit that really is there, so it corroborates spatially just as well.
  That difference is semantic, and `match_field` is where it lives.
*/
CREATE TYPE maps.strat_name_location_basis AS ENUM (
    'column_unit',
    'adjacent_column',
    'footprint',
    'none'
);

CREATE TABLE maps.legend_strat_names (
    legend_id integer NOT NULL
        REFERENCES maps.legend (legend_id) ON DELETE CASCADE,
    strat_name_id integer NOT NULL,
    match_field maps.strat_name_match_field NOT NULL,
    /** Did the rank the map's text asserted agree with the lexicon's?

      Recorded, never enforced. `macrostrat.strat_names.rank` has no `Suite`, so
      "New Hampshire Plutonic Suite" is stored as `Gp` while its own name says
      Suite, and a map may legitimately call a Macrostrat group a formation.
      Rejecting those cost 110 true matches on SGMC. NULL where the text asserted
      no rank. */
    rank_agrees boolean,
    /** Spatial corroboration, independent of the name. NULL only where no
      spatial test was run. */
    location_basis maps.strat_name_location_basis,
    /** Temporal corroboration. NULL where the legend entry carries no interval
      to compare against. */
    age_overlaps boolean,
    /** A human asserted this, and no matcher may withdraw it. Today this is
      `basis_col LIKE 'manual%'`, which is why every delete in the pipeline
      carries that predicate as a string test. */
    is_manual boolean NOT NULL DEFAULT false,
    /** Matching is re-run as the lexicon and the descriptions change, and
      `basis_col` recorded how a match was made but never when. */
    matched_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (legend_id, strat_name_id, match_field)
);

CREATE INDEX legend_strat_names_strat_name_id_idx
    ON maps.legend_strat_names USING btree (strat_name_id);

/* Read on every re-match, to be carried across it. */
CREATE INDEX legend_strat_names_manual_idx
    ON maps.legend_strat_names USING btree (legend_id) WHERE is_manual;

/* A map, legend entry, polygon or line relates to a reference by a verb from
  `macrostrat.ref_type`. A reference is written at the highest level it holds
  throughout -- the map, else the legend entry, else the feature -- and a
  feature's references are the union of all levels, so each table stays sparse.

  Provenance is stored, not read off `map_bounds.compilation_member`: membership
  says how maps are stacked, and `ngs-bedrock` stacks maps whose data came from
  the NGS release.
*/

/** A map's references. Any source, compilations included. */
CREATE TABLE maps.map_refs (
    source_id integer NOT NULL
        REFERENCES maps.sources (source_id) ON DELETE CASCADE,
    ref_id integer NOT NULL REFERENCES macrostrat.refs (id),
    ref_type text NOT NULL REFERENCES macrostrat.ref_type (id),
    PRIMARY KEY (source_id, ref_id, ref_type)
);

CREATE INDEX map_refs_ref_id_idx ON maps.map_refs USING btree (ref_id);

/** A legend entry's references, added to its map's. Only where they vary
  between units, as NGS Hawaiʻi's description sources do. */
CREATE TABLE maps.legend_refs (
    legend_id integer NOT NULL
        REFERENCES maps.legend (legend_id) ON DELETE CASCADE,
    ref_id integer NOT NULL REFERENCES macrostrat.refs (id),
    ref_type text NOT NULL REFERENCES macrostrat.ref_type (id),
    PRIMARY KEY (legend_id, ref_id, ref_type)
);

CREATE INDEX legend_refs_ref_id_idx ON maps.legend_refs USING btree (ref_id);

/** A polygon's references, added to its map's and its legend entry's. Only
  where they vary within a unit, as NGS Alaska's data sources do. */
CREATE TABLE maps.polygon_refs (
    map_id integer NOT NULL
        REFERENCES maps.polygons (map_id) ON DELETE CASCADE,
    ref_id integer NOT NULL REFERENCES macrostrat.refs (id),
    ref_type text NOT NULL REFERENCES macrostrat.ref_type (id),
    PRIMARY KEY (map_id, ref_id, ref_type)
);

CREATE INDEX polygon_refs_ref_id_idx ON maps.polygon_refs USING btree (ref_id);

/** A line's references, added to its map's. EGDI's faults come from HIKE, not
  from the surveys that drew its polygons. */
CREATE TABLE maps.line_refs (
    line_id integer NOT NULL
        REFERENCES maps.lines (line_id) ON DELETE CASCADE,
    ref_id integer NOT NULL REFERENCES macrostrat.refs (id),
    ref_type text NOT NULL REFERENCES macrostrat.ref_type (id),
    PRIMARY KEY (line_id, ref_id, ref_type)
);

CREATE INDEX line_refs_ref_id_idx ON maps.line_refs USING btree (ref_id);

/** The rows `maps.map_strat_names` held before it became a view.

  Transitional, and meant to be dropped. Twelve additive match passes wrote
  22,304,055 rows expressing 64,897 distinct facts, and all of it is matcher
  output that re-running a matcher reproduces -- except the 152 human-asserted
  matches, which the `legend-strat-names` migration carries across. It is kept
  only so the old answer can be diffed against the new one.

  Declared here rather than left undeclared so it does not surface as a pending
  drop in every schema plan. Deleting this declaration is how it eventually goes
  away, once a re-match has been compared against it.
*/
CREATE TABLE maps.map_strat_names_backup (
    map_id integer NOT NULL,
    strat_name_id integer NOT NULL,
    basis_col character varying(50)
);

/** Polygon-grain view of `maps.legend_strat_names`.

  The matching decision is made once per legend entry; this is where the polygons
  that share that entry get their copy of it, through `maps.map_legend`. It was a
  table, holding every copy: 22.3M rows for 64,897 facts.

  It stays under its old name, with its old columns, because the v2 API reads it
  --  `macrostrat-api/v2/geologic_units_burwell_nearby.ts` joins it on `map_id`,
  and ignores `basis_col` entirely -- and because `maps.map_units` matching scans
  it per source. Everything else in v2 reads the arrays built downstream of it
  (`maps.legend.strat_name_ids`, `public.lookup_<scale>.strat_name_ids`,
  `strat_name_children`, `concept_ids`), which are untouched: the two precedence
  ladders that build them keep reading this name.

  `basis_col` is therefore synthesized rather than stored. The mapping is exact
  for three of the four things the string used to pack:

      field   -> match_field
      _fspace -> location_basis = 'none' (no spatial corroboration at all)
      _ftime  -> NOT age_overlaps      (admitted on age fuzz)
      _ntime  -> age_overlaps IS NULL  (no interval to compare)

  `_fname` is never emitted. It meant "the fuzzy one of two differently
  pre-normalized column pairs was compared", and both sides are now normalized by
  the same function, so the distinction has no analogue. That loses nothing: both
  ladders already rank every non-`_fname` tier *above* the `_fname` family, so
  matches land at the stronger tiers without either ladder changing.
*/
CREATE VIEW maps.map_strat_names AS
SELECT
    ml.map_id,
    lsn.strat_name_id,
    (CASE
        WHEN lsn.is_manual THEN 'manual'
        ELSE lsn.match_field::text
            || CASE WHEN lsn.location_basis = 'none' THEN '_fspace' ELSE '' END
            || CASE
                   WHEN lsn.age_overlaps IS NULL THEN '_ntime'
                   WHEN lsn.age_overlaps IS FALSE THEN '_ftime'
                   ELSE ''
               END
    END)::character varying(50) AS basis_col
FROM maps.legend_strat_names lsn
JOIN maps.map_legend ml ON ml.legend_id = lsn.legend_id;

CREATE TABLE maps.map_units (
    map_id integer NOT NULL,
    unit_id integer NOT NULL,
    basis_col character varying(50)
);

-- `NOT VALID` for the same reason as `map_legend_map_id_fkey`.
ALTER TABLE maps.map_units ADD CONSTRAINT map_units_map_id_fkey
  FOREIGN KEY (map_id) REFERENCES maps.polygons (map_id) ON DELETE CASCADE NOT VALID;

/** Per-polygon cache of what the matches resolve to: the legend entry, its
  units, strat names, concepts and lithologies, the best age and a colour.
  Rebuilt a source at a time by `make_lookup` (`build-lookup-table.sql`), which
  is why it can reference what it is derived from and follow it on delete.

  Was `public.lookup_<scale>`, one table per scale beside the polygon partitions;
  the `maps-lookup-unified` migration merged them and left the old names as
  writable views (`02-views.sql`). The v2 API reads those; `scale` is here so the
  views are a filter, not a join, and `source_id` so a source's rows can be
  rebuilt and read without going through the polygons.
*/
CREATE TABLE maps.lookup (
    map_id integer PRIMARY KEY
        REFERENCES maps.polygons (map_id) ON DELETE CASCADE,
    source_id integer NOT NULL REFERENCES maps.sources (source_id),
    scale maps.map_scale NOT NULL,
    legend_id integer
        REFERENCES maps.legend (legend_id) ON DELETE CASCADE,
    unit_ids integer[],
    strat_name_ids integer[],
    concept_ids integer[],
    strat_name_children integer[],
    lith_ids integer[],
    lith_types text[],
    lith_classes text[],
    best_age_top numeric,
    best_age_bottom numeric,
    color character varying(20)
);

CREATE SEQUENCE maps.points_point_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE maps.points_point_id_seq OWNED BY maps.points.point_id;

CREATE TABLE maps.source_operations (
    id integer NOT NULL,
    source_id integer NOT NULL,
    user_id integer,
    operation text NOT NULL,
    app text NOT NULL,
    comments text,
    details jsonb,
    date timestamp with time zone DEFAULT now() NOT NULL
);

create table maps.line_type (
    id text not null primary key,
    description text
);

create table maps.point_type (
    id text not null primary key,
    description text
);

/** Which symbology a map's data supports; no row means unknown or absent. */
CREATE TABLE maps.source_symbology (
  source_id integer NOT NULL REFERENCES maps.sources(source_id) ON DELETE CASCADE,
  capability text NOT NULL,
  state text NOT NULL,
  PRIMARY KEY (source_id, capability),
  CONSTRAINT source_symbology_state_valid CHECK (
    capability IN ('location_certainty', 'source_color', 'pattern')
    AND state IN ('populated', 'validated')
  )
);

COMMENT ON TABLE maps.source_operations IS 'Tracks management operations for Macrostrat maps';

CREATE SEQUENCE maps.source_operations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE maps.source_operations_id_seq OWNED BY maps.source_operations.id;

ALTER TABLE ONLY maps.manual_matches ALTER COLUMN match_id SET DEFAULT nextval('maps.manual_matches_match_id_seq'::regclass);

ALTER TABLE ONLY maps.points ALTER COLUMN point_id SET DEFAULT nextval('maps.points_point_id_seq'::regclass);

ALTER TABLE ONLY maps.source_operations ALTER COLUMN id SET DEFAULT nextval('maps.source_operations_id_seq'::regclass);

ALTER TABLE ONLY maps.legend_liths
    ADD CONSTRAINT legend_liths_legend_id_lith_id_basis_col_key UNIQUE (legend_id, lith_id, basis_col);

ALTER TABLE ONLY maps.sources
    ADD CONSTRAINT map_sources_name_key UNIQUE (primary_table);

ALTER TABLE ONLY maps.source_operations
    ADD CONSTRAINT source_operations_pkey PRIMARY KEY (id);

/** The index set of `maps.polygons`.

  `(scale, geom)` does what partition pruning did: a request for one scale
  descends only that scale's subtree, whether the scale arrives as a literal, a
  subquery, a join qual or a bind parameter -- none of which a partial index per
  scale would serve. Needs `btree_gist` (`0000-globals.sql`) for the enum column.

  `(scale, source_id)` is the clustering order. Heap locality by scale is the
  one thing partitioning did that an index cannot: a scale-interleaved heap costs
  up to a quarter more buffer reads on low-zoom tiles (measured in the design
  note), so ingestion appends in scale order by nature and the order is restored
  periodically with `pg_repack -t maps.polygons` (online; it follows the
  cluster index) or `CLUSTER maps.polygons` (exclusive lock). The same holds for
  `maps.lines`.
*/
CREATE INDEX polygons_scale_geom_idx ON maps.polygons USING gist (scale, geom);

CREATE INDEX polygons_scale_source_id_idx ON maps.polygons USING btree (scale, source_id);

ALTER TABLE maps.polygons CLUSTER ON polygons_scale_source_id_idx;

CREATE INDEX polygons_source_id_idx ON maps.polygons USING btree (source_id);

CREATE INDEX polygons_orig_id_idx ON maps.polygons USING btree (orig_id);

CREATE INDEX polygons_name_idx ON maps.polygons USING btree (name);

CREATE INDEX polygons_t_interval_idx ON maps.polygons USING btree (t_interval);

CREATE INDEX polygons_b_interval_idx ON maps.polygons USING btree (b_interval);

CREATE INDEX lines_scale_geom_idx ON maps.lines USING gist (scale, geom);

CREATE INDEX lines_scale_source_id_idx ON maps.lines USING btree (scale, source_id);

ALTER TABLE maps.lines CLUSTER ON lines_scale_source_id_idx;

CREATE INDEX lines_source_id_idx ON maps.lines USING btree (source_id);

CREATE INDEX lines_orig_id_idx ON maps.lines USING btree (orig_id);

CREATE INDEX lookup_source_id_idx ON maps.lookup USING btree (source_id);

CREATE INDEX lookup_legend_id_idx ON maps.lookup USING btree (legend_id);

CREATE INDEX lookup_concept_ids_idx ON maps.lookup USING gin (concept_ids);

CREATE INDEX lookup_lith_ids_idx ON maps.lookup USING gin (lith_ids);

CREATE INDEX lookup_strat_name_children_idx ON maps.lookup USING gin (strat_name_children);

CREATE INDEX legend_liths_legend_id_idx ON maps.legend_liths USING btree (legend_id);

CREATE INDEX legend_liths_lith_id_idx ON maps.legend_liths USING btree (lith_id);

CREATE INDEX legend_source_id_idx ON maps.legend USING btree (source_id);

CREATE INDEX manual_matches_map_id_idx ON maps.manual_matches USING btree (map_id);

CREATE INDEX manual_matches_strat_name_id_idx ON maps.manual_matches USING btree (strat_name_id);

CREATE INDEX manual_matches_unit_id_idx ON maps.manual_matches USING btree (unit_id);

CREATE INDEX map_liths_lith_id_idx ON maps.map_liths USING btree (lith_id);

CREATE INDEX map_liths_map_id_idx ON maps.map_liths USING btree (map_id);

CREATE INDEX map_units_map_id_idx ON maps.map_units USING btree (map_id);

CREATE INDEX map_units_unit_id_idx ON maps.map_units USING btree (unit_id);

CREATE INDEX points_geom_idx ON maps.points USING gist (geom);

CREATE INDEX points_source_id_idx ON maps.points USING btree (source_id);

CREATE INDEX sources_rgeom_idx ON maps.sources USING gist (rgeom);

CREATE INDEX sources_web_geom_idx ON maps.sources USING gist (web_geom);

ALTER TABLE maps.lines
    ADD CONSTRAINT lines_source_id_fkey FOREIGN KEY (source_id) REFERENCES maps.sources(source_id);

ALTER TABLE ONLY maps.points
    ADD CONSTRAINT points_source_id_fkey FOREIGN KEY (source_id) REFERENCES maps.sources(source_id);

ALTER TABLE maps.polygons
    ADD CONSTRAINT polygons_source_id_fkey FOREIGN KEY (source_id) REFERENCES maps.sources(source_id);

ALTER TABLE ONLY maps.source_operations
    ADD CONSTRAINT source_operations_source_id_fkey FOREIGN KEY (source_id) REFERENCES maps.sources(source_id) ON DELETE CASCADE;

ALTER TABLE ONLY maps.source_operations
    ADD CONSTRAINT source_operations_user_id_fkey FOREIGN KEY (user_id) REFERENCES macrostrat_auth."user"(id) ON DELETE SET NULL;






