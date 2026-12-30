
/** The Postgres Operator can only create roles with dashes, not underscores.
    We try to shadow important roles here. **/

CREATE ROLE macrostrat_admin;
GRANT macrostrat_admin TO "macrostrat-admin";

CREATE ROLE macrostrat;

-- The declarative build applies each subsystem as its owning role (SET ROLE), so
-- objects are born owned rather than re-owned with ALTER … OWNER TO. That needs:
--   1. the connector to be able to SET ROLE macrostrat — superusers already can;
--      this covers a non-superuser connector (it connects via macrostrat_admin).
GRANT macrostrat TO macrostrat_admin;
GRANT macrostrat TO "macrostrat-admin";
--   2. macrostrat to create (and thereby own) its own schemas in whatever database
--      it is applied to. current_database() can't appear in a plain GRANT, so wrap it.
DO $$ BEGIN
  EXECUTE format('GRANT CREATE ON DATABASE %I TO macrostrat', current_database());
END $$;

-- Read-only access for the operator's macrostrat-reader login (e.g. `db copy` sources)
CREATE ROLE macrostrat_reader;
GRANT macrostrat_reader TO "macrostrat-reader";

-- Role for read-only access from Rockd
CREATE ROLE rockd_reader;
GRANT rockd_reader TO "rockd-reader";

CREATE ROLE xdd_writer;
GRANT xdd_writer TO "xdd-writer";

-- Roles for auth/Postgrest system Macrostrat API
-- copied straight from the Postgrest config
CREATE ROLE postgrest LOGIN NOINHERIT NOCREATEDB NOCREATEROLE NOSUPERUSER;

-- For someone who is not logged in
CREATE ROLE web_anon NOLOGIN;

-- For a general logged-in user. Anyone with an ORCID iD can sign in on their
-- own recognizance, so this tier gains nothing substantial over web_anon.
CREATE ROLE web_user NOLOGIN;

-- For a user an administrator has designated: may *view* anything, including
-- work in progress, but makes no edits of record. Grant read access for
-- signed-in collaborators here rather than to web_user.
CREATE ROLE web_authorized NOLOGIN;

-- For a Macrostrat administrator: the only tier that makes real edits.
CREATE ROLE web_admin NOLOGIN;

-- Postgrest is our 'authenticator' role
-- We need to allow it to switch to the web roles
GRANT web_anon TO postgrest;
GRANT web_user TO postgrest;
GRANT web_authorized TO postgrest;
GRANT web_admin TO postgrest;

-- API v3 connects as the owner and assumes a web role per transaction, so
-- row-level security sees its caller as it sees PostgREST's.
GRANT web_anon TO macrostrat;
GRANT web_user TO macrostrat;
GRANT web_authorized TO macrostrat;
GRANT web_admin TO macrostrat;

-- The tiers nest: each inherits everything granted to the one below it.
GRANT web_anon TO web_user;
GRANT web_user TO web_authorized;
GRANT web_authorized TO web_admin;


GRANT REFERENCES ON spatial_ref_sys TO macrostrat;
GRANT SELECT ON spatial_ref_sys TO macrostrat;

--   3. macrostrat to register the topologies it creates (`map-topology`). PostGIS
--      records them in its own tables, which `CreateTopology` and
--      `AddTopoGeometryColumn` write to.
GRANT SELECT, INSERT, UPDATE, DELETE ON topology.topology, topology.layer TO macrostrat;
GRANT USAGE, SELECT, UPDATE ON SEQUENCE topology.topology_id_seq TO macrostrat;

/** Create a low-privilege role for the logs pipeline to write to usage_stats. */
CREATE ROLE logs_writer;
-- Grant this access to the corresponding K8s-created user if it exists.
GRANT logs_writer TO "logs-writer";
