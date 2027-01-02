"""API reference pages: Scalar at `/docs`, with ReDoc as the fallback at `/redoc`."""

import json

from fastapi import APIRouter
from fastapi.openapi.docs import get_redoc_html
from fastapi.responses import HTMLResponse

TITLE = "Macrostrat API v3"
# The tile server's address serves this page too, hence the pointer for tiles.
DESCRIPTION = """
> **API v3 is in development and will continue to change.** Routes and responses may be
> altered or removed without notice. For published work and applications, use
> [API v2](https://macrostrat.org/api/v2).

[Data services](https://macrostrat.org/docs/data-services) describes Macrostrat's public
API and map tiles.
"""
SCALAR_VERSION = "1.87.1"
SCALAR_URL = (
    "https://cdn.jsdelivr.net/npm/@scalar/api-reference"
    f"@{SCALAR_VERSION}/dist/browser/standalone.js"
)
# Pins the bundle's bytes; recompute when changing the version.
SCALAR_INTEGRITY = "sha256-HKm81Gz6L0wyhKAefJSpHGo62swLiN++aqWtUMP4oC4="

# Relative, so the spec resolves under whichever prefix the page is served at.
SCALAR_CONFIG = {
    "url": "openapi.json",
    # Scalar's hosted AI agent would send our spec to a third party.
    "agent": {"disabled": True},
    "showDeveloperTools": "never",
}

router = APIRouter(include_in_schema=False)


def scalar_html() -> str:
    config = json.dumps(SCALAR_CONFIG).replace("</", "<\\/")
    return f"""<!doctype html>
<html>
  <head>
    <title>{TITLE}</title>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
  </head>
  <body>
    <div id="app"></div>
    <script src="{SCALAR_URL}" integrity="{SCALAR_INTEGRITY}" crossorigin="anonymous"></script>
    <script>Scalar.createApiReference("#app", {config});</script>
  </body>
</html>
"""


@router.get("/docs")
def docs():
    return HTMLResponse(scalar_html())


@router.get("/redoc")
def redoc():
    return get_redoc_html(openapi_url="openapi.json", title=TITLE)
