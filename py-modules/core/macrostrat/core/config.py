import sys
from enum import Enum
from os import environ, getenv
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from dynaconf import Dynaconf, Validator
from sqlalchemy.engine import make_url
from sqlalchemy.engine.url import URL

from macrostrat.app_frame.secrets import as_secret, is_secret_ref, reveal
from macrostrat.core.environment import policy_from_settings
from macrostrat.utils import get_logger

from .config_loader import config_version, load_settings_v2
from .connections import (
    DEFAULT_DATABASE,
    DatabaseRole,
    MissingCredential,
    connection_for,
    connections_for,
)
from .exc import ConfigError, UnknownEnvironment
from .resolvers import cast_sources, setup_source_roots_environment
from .storage import (
    DEFAULT_ENDPOINT,
    buckets_for,
    endpoints_for,
    token_signing_key_value,
)
from .utils import (
    convert_to_string,
    environments_in,
    find_macrostrat_config,
    normalize_macrostrat_env,
    path_list_resolver,
)

log = get_logger(__name__)


class BackendType(str, Enum):
    Kubernetes = "kubernetes"
    DockerCompose = "docker-compose"


class MacrostratConfig(Dynaconf):
    """Macrostrat config manager that reads from a TOML file"""

    config_file: Path
    srcroot: Path

    def __init__(self):
        cfg = find_macrostrat_config()
        settings_files = []
        should_load_environments = False

        if cfg is not None:
            settings_files.append(cfg)
            env = normalize_macrostrat_env(cfg)
            if env is not None:
                # A remembered environment has already been checked against
                # this file; an explicit one has not. Dynaconf would accept any
                # name and yield an empty environment, so refuse here, with
                # the list of names that would have worked.
                available = environments_in(cfg)
                if env not in available:
                    raise UnknownEnvironment(env, available, cfg)
                should_load_environments = True

        env_kwargs = dict()
        if should_load_environments:
            env_kwargs = dict(
                environments=True,
                env_switcher="MACROSTRAT_ENV",
            )

        super().__init__(
            envvar_prefix="MACROSTRAT",
            settings_files=settings_files,
            # We load dotenv files on our own
            load_dotenv=False,
            **env_kwargs,
        )
        if not hasattr(self, "env") or not should_load_environments:
            self.env = None

        self._connections = None
        self._endpoints = None

        self.config_file = None
        if cfg is not None:
            self.config_file = Path(cfg)

        # TODO: this enables sketchy behavior and tight coupling and should be removed.
        # However it is a useful hack for now
        self.srcroot = Path(__file__).parent.parent.parent.parent.parent

    def all_environments(self):
        # Parse out top-level headers from TOML file
        return _all_environments(self.config_file)

    def database_connections(self):
        """Every database configured for the active environment, by name.

        A method rather than an attribute because the credentials these name
        may live in a password manager: building this must not fetch anything,
        and exposing it as a settings *value* would invite eager resolution.
        """
        if self._connections is None:
            self._connections = connections_for(self)
        return self._connections

    def database_connection(self, name: str = DEFAULT_DATABASE):
        """One named database, composed but not yet resolved."""
        return self.database_connections().get(name, None)

    def database_url(self, role=DatabaseRole.Reader, name: str = DEFAULT_DATABASE):
        """A connection URL for *role* of *name*, resolving its credential now."""
        from .safety import resolve_database_url

        return resolve_database_url(self, role, name)

    def storage_endpoints(self):
        """Every storage endpoint for the active environment, by name."""
        if self._endpoints is None:
            self._endpoints = endpoints_for(self)
        return self._endpoints

    def storage_endpoint(self, name: str = DEFAULT_ENDPOINT):
        """One named storage endpoint, credentials unresolved."""
        return self.storage_endpoints().get(name, None)

    def buckets(self):
        """The environment's logical-name to bucket-name mapping."""
        return buckets_for(self)

    def resolve_token_signing_key(self):
        """The JWT signing key, resolving it now if it names a secret.

        Named `resolve_…` rather than `token_signing_key` deliberately: the
        latter is the config key's own name, and Dynaconf resolves keys through
        attribute access, so a method by that name shadows the value it reads.

        Separate from every other accessor because of what it grants: a JWT
        signed with this and carrying `role: web_admin` is honoured by
        PostgREST, so this value is equivalent to unrestricted write access.
        Callers should be countable.
        """
        return reveal(as_secret(token_signing_key_value(self)))

    def get(self, key, default=None):
        if not "." in key:
            return getattr(self, key, default)

        keys = key.split(".")
        for k in keys:
            if k not in self:
                return default
            self = getattr(self, k)
        return self


def _all_environments(config_file: Path):
    """The selectable environments in a config file. See `environments_in`."""
    return environments_in(config_file)


def _warn_legacy_config(config_file: Path):
    # stderr, so that piped command output stays clean
    print(
        f"Warning: {config_file} uses the legacy configuration format, which is "
        "deprecated and will be removed. Add `config_version = 2` and rename the "
        "keys the loader reports; see macrostrat.example.toml.",
        file=sys.stderr,
    )


# Two loaders share this module. A file that declares `config_version = 2`
# (or a process with MACROSTRAT_CONFIG_VERSION=2) is read by the schema-
# validated loader in `config_loader`; everything else takes the deprecated
# Dynaconf path below. Both produce a `settings` object with the same surface,
# so nothing after this block needs to know which one it got.
_config_file = find_macrostrat_config()
CONFIG_VERSION = config_version(_config_file)
IS_V2 = CONFIG_VERSION >= 2

if IS_V2:
    settings = load_settings_v2(_config_file, normalize_macrostrat_env(_config_file))
else:
    if _config_file is not None:
        _warn_legacy_config(_config_file)
    settings = MacrostratConfig()

    settings.validators.register(
        # `must_exist` is causing huge problems
        Validator("COMPOSE_ROOT", cast=Path),
        Validator(
            "env_files",
            cast=path_list_resolver(settings, require_file=True),
            default=None,
        ),
        Validator(
            "script_dirs",
            cast=path_list_resolver(settings, require_directory=True),
            default=None,
        ),
        Validator("pg_database", cast=convert_to_string, default=None),
        # Backend information. We could potentially infer this from other environment variables
        Validator("backend", default="kubernetes", cast=BackendType),
        Validator("sources", cast=cast_sources, default=None),
        # Settings to control the location of arbitrary named databases
        Validator("databases", default={}),
        Validator("log_modules", cast=list, default=["macrostrat"]),
        Validator("base_url", cast=convert_to_string, default="https://macrostrat.org"),
        Validator("tiles_url", default=None),
    )

macrostrat_env = getattr(settings, "env", None) or "default"

if env_files := getattr(settings, "env_files", None):
    for env in env_files:
        log.info(f"Loading environment variables from {env}")
        # Resolve env file from settings path
        if not Path(env).is_absolute():
            env = settings.config_file.parent / env
        load_dotenv(env)

# Validate settings
if not IS_V2:
    settings.validators.validate()


# Settings for storage, if provided.
#
# As with `pg_database`, an environment whose storage credentials *name* secrets
# gets no ambient STORAGE_* variables: resolving them here would fetch on every
# invocation and hand the pair to every subprocess. Reach them through
# settings.storage_endpoint(...).credentials() instead.
if storage := settings.get("storage", None):
    access_key = settings.get("storage.access_key", None)
    secret_key = settings.get("storage.secret_key", None)
    if is_secret_ref(access_key) or is_secret_ref(secret_key):
        log.info(
            "Storage credentials for this environment name secrets; deferring "
            "resolution and skipping the STORAGE_* environment export."
        )
    else:
        if access_key is None or secret_key is None:
            raise ValueError("Access key and secret key must be provided for storage")

        environ["STORAGE_ACCESS_KEY"] = access_key
        environ["STORAGE_SECRET_KEY"] = secret_key


def _ambient_database_url(settings, name: str = DEFAULT_DATABASE) -> Optional[str]:
    """The URL of database *name* exported into the process environment, or None.

    A literal config — a `pg_database` URL, or a `[<env>.database]` table whose
    login is written in the file — keeps the ambient PG* / POSTGRES_* variables
    it has always had: the local compose stack and the legacy commands read
    them. It is composed through the connection registry so both shapes count.

    A credential that *names* a secret cannot take this path: resolving it here
    would put a password-manager prompt in front of every `macrostrat`
    invocation and hand the credential to every subprocess — the leak this
    indirection exists to close. Such an environment gets no ambient PG*
    variables at all; callers reach the credential through
    `settings.database_url(role=...)`, and commands that genuinely need PG* for
    a subprocess build it for that subprocess (see `db psql`). Adopting a
    reference is therefore also how an environment opts out of ambient
    credentials.

    The writer login is exported, matching what the single-URL form has always
    carried. A literal table with distinct read and write logins is a remote
    environment that should be on references anyway.
    """
    conn = settings.database_connection(name)
    if conn is None:
        return None
    if conn.requires_resolution(DatabaseRole.Writer):
        log.info(
            "The credential for database %r names a secret (%s); deferring "
            "resolution and skipping its environment export.",
            name,
            conn.location(DatabaseRole.Writer),
        )
        return None
    try:
        return exported_database_url(conn)
    except MissingCredential:
        # A table with no password at all: nothing to export, and `url()`
        # will say so clearly when something asks.
        return None


def exported_database_url(conn, role=DatabaseRole.Writer) -> str:
    """*conn*'s URL as a plain string fit for another process's environment.

    Resolves the credential. The registry stamps
    `application_name=macrostrat-cli/...` on every URL it composes; that
    attribution is right for this process and wrong for the services that read
    an exported variable, so it is dropped unless the config asked for one.
    """
    url = conn.url(role)
    configured = getattr(conn, "options", None) or {}
    if "application_name" not in configured:
        query = {k: v for k, v in url.query.items() if k != "application_name"}
        url = url.set(query=query)
    return url.render_as_string(hide_password=False)


def export_database_environment(pg_database: str, env=environ) -> None:
    """Set the libpq / compose variables for the default database on *env*.

    Shared by the import-time path (a literal config) and the command-time
    path (`export_compose_environment`, for a vaulted one).
    """
    url = make_url(pg_database)

    env["PGHOST"] = url.host
    env["PGPORT"] = str(url.port)

    for v in ("PGPASSWORD", "POSTGRES_PASSWORD"):
        env[v] = url.password

    for v in ("PGUSER", "POSTGRES_USER"):
        env[v] = url.username

    for v in ("PGDATABASE", "POSTGRES_DB"):
        env[v] = url.database

    # Used for local running of Macrostrat
    env["MACROSTRAT_DB_PORT"] = str(url.port)

    env["MACROSTRAT_DATABASE_URL"] = pg_database


# A database connection string for PostgreSQL, when the config holds it in
# plaintext. None for a vaulted credential — see `_ambient_database_url`.
PG_DATABASE = _ambient_database_url(settings)
url = None
if PG_DATABASE is not None:
    # On mac and windows, we need to use the docker host `host.docker.internal` or `host.lima.internal`, etc.
    docker_localhost = getattr(settings, "docker_localhost", None) or "localhost"
    PG_DATABASE_DOCKER = PG_DATABASE.replace("localhost", docker_localhost)

    # add this to the settings.databases mapping (the v2 registry already
    # answers `databases["macrostrat"]`, and its mapping is not for writing)
    if not IS_V2:
        settings.databases["macrostrat"] = PG_DATABASE

    # Set environment variables
    url = make_url(PG_DATABASE)
    export_database_environment(PG_DATABASE)

mysql_database = getattr(settings, "mysql_database", None)
if mysql_database is not None:
    mysql_database: URL = make_url(mysql_database).set(drivername="mysql+pymysql")
    # TODO: handle this more intelligently


# Legacy shim: the API and the compose stack read the elevation database from
# ELEVATION_DATABASE_URL. The top-level `elevation_database` key is honoured as
# before; failing that, an `elevation` entry in `[<env>.databases]` is exported
# under the same rule as PG* — a literal exports, a reference does not. Goes
# away when the compose commands build their own environment (see the
# Configuration model note).
elevation_database = getattr(settings, "elevation_database", None)
if not elevation_database:
    elevation_database = _ambient_database_url(settings, "elevation")
if elevation_database:
    environ["ELEVATION_DATABASE_URL"] = elevation_database


environ["PG_DATABASE_CONTAINER"] = getattr(
    settings, "pg_database_container", "postgis/postgis:15-3.4"
)

# The active environment's safety policy: its class, and the gate guarding each
# scope of write. Resolved eagerly so that a fail-closed inference warns once
# per invocation rather than at some arbitrary later point.
settings.policy = policy_from_settings(settings)

# Note: the database connection is deliberately *not* materialised here. Use
# settings.database_connection() / settings.database_url(role=...).

# Set defaults
# Ideally we should be able to do this in the settings object
settings.offline = getattr(settings, "offline", False)

project_name = "macrostrat"
if macrostrat_env is not None:
    project_name = "macrostrat_" + macrostrat_env

environ["COMPOSE_PROJECT_NAME"] = project_name
settings.project_name = environ["COMPOSE_PROJECT_NAME"]

# Docker compose file
compose_file = getattr(settings, "compose_file", None)
if compose_file is None:
    root = getattr(settings, "compose_root", None)
    if root is not None:
        compose_root = Path(root).expanduser()
        environ["COMPOSE_ROOT"] = str(compose_root)
        compose_file = compose_root / "docker-compose.yaml"
if compose_file is not None:
    environ["COMPOSE_FILE"] = str(compose_file)


# A database connection string for MySQL
# This should eventually become optional if it isn't already
MYSQL_DATABASE = getattr(settings, "mysql_database", None)

if mapbox_token := getattr(settings, "mapbox_token", None):
    environ["MAPBOX_TOKEN"] = mapbox_token

# The *top-level* `secret_key` is the JWT signing key for api-v3 and, through
# `PGRST_JWT_SECRET`, for PostgREST — not a storage credential despite sharing
# the name with `[<env>.storage].secret_key`.
#
# It is the highest-privilege value in the config: signing `role: web_admin`
# mints a session that PostgREST honours, so holding it confers full write
# capability without touching a database password or passing any write gate.
# Exporting it at import put it in the environment of every subprocess of every
# command, and in `macrostrat self printenv`. A reference is therefore deferred
# like any other credential — reach it through settings.token_signing_key().
_token_signing_key = token_signing_key_value(settings)
if is_secret_ref(_token_signing_key):
    log.info(
        "The token-signing key for this environment names a secret; deferring "
        "resolution and skipping the SECRET_KEY environment export."
    )
elif _token_signing_key is not None:
    environ["SECRET_KEY"] = _token_signing_key

environ["MACROSTRAT_ROOT"] = str(settings.srcroot)


setup_source_roots_environment(settings.sources)

# Settings for local installation
