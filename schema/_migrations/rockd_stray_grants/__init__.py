"""Remove direct `public` grants to `"rockd-reader"` and `rockd`, and their defaults.

`"rockd-reader"` reads through `rockd_reader`; `rockd` needs nothing here.
"""

from macrostrat.database import Database
from macrostrat.schema_management import Migration

_ROLES = ["rockd-reader", "rockd"]
_DEFAULTS_OWNER = "macrostrat-admin"


def _existing(db: Database, roles: list[str]) -> list[str]:
    rows = db.run_query(
        "SELECT rolname FROM pg_roles WHERE rolname = ANY(:roles)", {"roles": roles}
    )
    return [r.rolname for r in rows]


def _no_direct_grants(db: Database) -> bool:
    return not db.run_query(
        """
        SELECT 1 FROM information_schema.role_table_grants
        WHERE table_schema = 'public' AND grantee = ANY(:roles)
        LIMIT 1
        """,
        {"roles": _ROLES},
    ).scalar()


def _no_default_grants(db: Database) -> bool:
    return not db.run_query(
        """
        SELECT 1 FROM pg_default_acl d, aclexplode(d.defaclacl) a
        WHERE d.defaclnamespace = 'public'::regnamespace
          AND pg_get_userbyid(a.grantee) = ANY(:roles)
        LIMIT 1
        """,
        {"roles": _ROLES},
    ).scalar()


class RockdStrayGrantsMigration(Migration):
    name = "rockd-stray-grants"
    subsystem = "core"
    description = """
    Revoke direct grants to "rockd-reader" and rockd in public, and the
    "macrostrat-admin" default privileges that granted them.
    """
    # The grants and defaults belong to "macrostrat-admin", which `macrostrat` can't revoke.
    owner = None
    readiness_state = "ga"

    postconditions = [_no_direct_grants, _no_default_grants]

    def apply(self, db: Database):
        roles = ", ".join(f'"{r}"' for r in _existing(db, _ROLES))
        if not roles:
            return
        db.run_sql(f"REVOKE ALL ON ALL TABLES IN SCHEMA public FROM {roles}")
        db.run_sql(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM {roles}")
        if _existing(db, [_DEFAULTS_OWNER]):
            for kind in ("TABLES", "SEQUENCES"):
                db.run_sql(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE "{_DEFAULTS_OWNER}"'
                    f" IN SCHEMA public REVOKE ALL ON {kind} FROM {roles}"
                )
