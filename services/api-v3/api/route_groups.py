"""Route groups: which requests a pod answers and which resources it starts.

Every pod declares every route, so its OpenAPI document is complete wherever it
is served from. `API_V3_ROUTES` names the groups a pod answers; the gateway sends
each group's paths to its own Deployment by the same patterns
(`services/api-gateway/config/caddy/routes.caddy`).
"""

import re
from enum import Enum
from os import environ
from typing import Iterable, Optional

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = [
    "RouteGroup",
    "RouteGroupGuard",
    "RASTER_PATH",
    "TILE_PATH",
    "route_group",
    "selected_route_groups",
]


class RouteGroup(str, Enum):
    api = "api"
    tiles = "tiles"
    raster = "raster"


# Mirrored in routes.caddy; `test_route_groups` holds the two to the same text.
RASTER_PATH = re.compile(r"^/(cog|rasters|elevation)(/|$)")
TILE_PATH = re.compile(r"/[0-9]+/[0-9]+/[0-9]+(@[0-9]+x)?(\.[a-z]+)?$|/tilejson\.json$")

# Probes and documentation, answered by every group.
SHARED_PATHS = frozenset({"/health", "/version", "/docs", "/redoc", "/openapi.json"})


def route_group(path: str) -> RouteGroup:
    if RASTER_PATH.search(path):
        return RouteGroup.raster
    if TILE_PATH.search(path):
        return RouteGroup.tiles
    return RouteGroup.api


def selected_route_groups(value: Optional[str] = None) -> frozenset[RouteGroup]:
    """The groups named by `value` or `API_V3_ROUTES`; every group when unset."""
    if value is None:
        value = environ.get("API_V3_ROUTES", "")
    names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        return frozenset(RouteGroup)
    return frozenset(RouteGroup(name) for name in names)


class RouteGroupGuard:
    """Refuses requests for other groups' paths, so a misroute is visible."""

    def __init__(self, app: ASGIApp, groups: Iterable[RouteGroup]):
        self.app = app
        self.groups = frozenset(groups)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or self._answers(scope["path"]):
            await self.app(scope, receive, send)
            return
        group = route_group(scope["path"]).value
        response = PlainTextResponse(
            f"This server does not answer {group} routes", status_code=421
        )
        await response(scope, receive, send)

    def _answers(self, path: str) -> bool:
        if path in SHARED_PATHS:
            return True
        return route_group(path) in self.groups
