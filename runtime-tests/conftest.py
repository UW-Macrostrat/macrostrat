"""Hosts the runtime tests run against.

`MACROSTRAT_BASE_URL` and `MACROSTRAT_TILES_URL` override; otherwise the active
environment's `base_url` and `tiles_url` when run by `macrostrat test runtime`,
else development.
"""

import sys
from os import environ

from pytest import fixture

DEFAULTS = {
    "base_url": "https://dev.macrostrat.org",
    "tiles_url": "https://tiles.dev.macrostrat.org",
}


def _setting(name: str, default=None) -> str:
    if value := environ.get(f"MACROSTRAT_{name.upper()}"):
        return value.rstrip("/")
    # Only if the CLI already loaded it: importing settings here could prompt.
    config = sys.modules.get("macrostrat.core.config")
    if config is not None and (value := getattr(config.settings, name, None)):
        return str(value).rstrip("/")
    if default is not None:
        return default
    return DEFAULTS.get(name, None)


@fixture(scope="session")
def base_url() -> str:
    return _setting("base_url")


@fixture(scope="session")
def tiles_url() -> str:
    return _setting("tiles_url")


@fixture(scope="session")
def web_url(base_url) -> str:
    # A base URL given in the environment names the site too, over the CLI's web URL.
    if "MACROSTRAT_BASE_URL" in environ and "MACROSTRAT_WEB_URL" not in environ:
        return base_url
    return _setting("web_url", base_url)
