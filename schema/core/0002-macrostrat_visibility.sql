/** Visibility by project.

  A project marked `is_private` is seen only by its members and by designated
  users. The rule is stated once, on `macrostrat.projects`; every table beneath
  defers to the table above it, so a column, unit or lookup row is visible exactly
  when its project is.

  The table owner is exempt from row-level security, so migrations, the CLI and
  pipelines see every row. A session with no caller sees public rows only.
*/

-- The caller's memberships, read past the grants on `macrostrat_auth`.
SET check_function_bodies = off;
CREATE OR REPLACE FUNCTION macrostrat.current_project_roles()
    RETURNS TABLE (project_id integer, role text)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path = pg_catalog
    AS $$
  SELECT m.project_id, m.role
  FROM macrostrat_auth.project_member m
  WHERE m.user_id = public.current_app_user_id();
$$;
SET check_function_bodies = on;
ALTER FUNCTION macrostrat.current_project_roles() OWNER TO macrostrat;

/* Projects: three permissive policies, which Postgres combines with OR.
   Membership is granted to `web_user` alone, so a session that cannot assume a
   web role gains nothing by setting `request.jwt.claims` itself. */
ALTER TABLE macrostrat.projects ENABLE ROW LEVEL SECURITY;

CREATE POLICY projects_public ON macrostrat.projects FOR SELECT
  USING (NOT is_private);
CREATE POLICY projects_member ON macrostrat.projects FOR SELECT TO web_user
  USING (id IN (SELECT project_id FROM macrostrat.current_project_roles()));
CREATE POLICY projects_all ON macrostrat.projects FOR SELECT TO web_authorized
  USING (true);

-- Keyed by project
ALTER TABLE macrostrat.projects_tree ENABLE ROW LEVEL SECURITY;
CREATE POLICY projects_tree_visible ON macrostrat.projects_tree FOR SELECT
  USING (
    parent_id IN (SELECT id FROM macrostrat.projects)
    AND child_id IN (SELECT id FROM macrostrat.projects)
  );

ALTER TABLE macrostrat.col_groups ENABLE ROW LEVEL SECURITY;
CREATE POLICY col_groups_visible ON macrostrat.col_groups FOR SELECT
  USING (project_id IN (SELECT id FROM macrostrat.projects));

ALTER TABLE macrostrat.cols ENABLE ROW LEVEL SECURITY;
CREATE POLICY cols_visible ON macrostrat.cols FOR SELECT
  USING (project_id IN (SELECT id FROM macrostrat.projects));

ALTER TABLE macrostrat.lookup_units ENABLE ROW LEVEL SECURITY;
CREATE POLICY lookup_units_visible ON macrostrat.lookup_units FOR SELECT
  USING (project_id IN (SELECT id FROM macrostrat.projects));

-- Keyed by column
ALTER TABLE macrostrat.col_areas ENABLE ROW LEVEL SECURITY;
CREATE POLICY col_areas_visible ON macrostrat.col_areas FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

ALTER TABLE macrostrat.col_refs ENABLE ROW LEVEL SECURITY;
CREATE POLICY col_refs_visible ON macrostrat.col_refs FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

ALTER TABLE macrostrat.col_notes ENABLE ROW LEVEL SECURITY;
CREATE POLICY col_notes_visible ON macrostrat.col_notes FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

ALTER TABLE macrostrat.sections ENABLE ROW LEVEL SECURITY;
CREATE POLICY sections_visible ON macrostrat.sections FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

ALTER TABLE macrostrat.units ENABLE ROW LEVEL SECURITY;
CREATE POLICY units_visible ON macrostrat.units FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

ALTER TABLE macrostrat.units_sections ENABLE ROW LEVEL SECURITY;
CREATE POLICY units_sections_visible ON macrostrat.units_sections FOR SELECT
  USING (col_id IN (SELECT id FROM macrostrat.cols));

-- Keyed by section: a boundary's units may be null
ALTER TABLE macrostrat.unit_boundaries ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_boundaries_visible ON macrostrat.unit_boundaries FOR SELECT
  USING (section_id IN (SELECT id FROM macrostrat.sections));

-- Keyed by unit
ALTER TABLE macrostrat.unit_liths ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_liths_visible ON macrostrat.unit_liths FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_environs ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_environs_visible ON macrostrat.unit_environs FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_strat_names ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_strat_names_visible ON macrostrat.unit_strat_names FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_econs ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_econs_visible ON macrostrat.unit_econs FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_tectonics ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_tectonics_visible ON macrostrat.unit_tectonics FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_seq_strat ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_seq_strat_visible ON macrostrat.unit_seq_strat FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_measures ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_measures_visible ON macrostrat.unit_measures FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_measures_pbdb ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_measures_pbdb_visible ON macrostrat.unit_measures_pbdb FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_dates ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_dates_visible ON macrostrat.unit_dates FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_notes ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_notes_visible ON macrostrat.unit_notes FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_contacts ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_contacts_visible ON macrostrat.unit_contacts FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.unit_equiv ENABLE ROW LEVEL SECURITY;
CREATE POLICY unit_equiv_visible ON macrostrat.unit_equiv FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.units_datafiles ENABLE ROW LEVEL SECURITY;
CREATE POLICY units_datafiles_visible ON macrostrat.units_datafiles FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.pbdb_matches ENABLE ROW LEVEL SECURITY;
CREATE POLICY pbdb_matches_visible ON macrostrat.pbdb_matches FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.lookup_unit_liths ENABLE ROW LEVEL SECURITY;
CREATE POLICY lookup_unit_liths_visible ON macrostrat.lookup_unit_liths FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.lookup_unit_intervals ENABLE ROW LEVEL SECURITY;
CREATE POLICY lookup_unit_intervals_visible ON macrostrat.lookup_unit_intervals FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));

ALTER TABLE macrostrat.lookup_unit_attrs_api ENABLE ROW LEVEL SECURITY;
CREATE POLICY lookup_unit_attrs_api_visible ON macrostrat.lookup_unit_attrs_api FOR SELECT
  USING (unit_id IN (SELECT id FROM macrostrat.units));
