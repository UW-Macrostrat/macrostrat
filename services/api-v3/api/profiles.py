"""Profiles: which requests a pod answers and which resources it starts.

Every pod declares every route, so its OpenAPI document is complete wherever it
is served from. `APP_PROFILE` names the profiles a pod answers; the gateway sends
each profile's paths to its own Deployment by the same patterns
(`services/api-gateway/config/caddy/routes.caddy`).
"""

import re
from enum import Enum
from os import environ
from typing import Iterable, Optional

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = [
    "Profile",
    "ProfileGuard",
    "RASTER_PATH",
    "TILE_PATH",
    "profile_for",
    "active_profiles",
]


class Profile(str, Enum):
    api = "api"
    tiles = "tiles"
    raster = "raster"


# Mirrored in routes.caddy; `test_profiles` holds the two to the same text.
RASTER_PATH = re.compile(r"^/(cog|rasters|elevation)(/|$)")
TILE_PATH = re.compile(r"/[0-9]+/[0-9]+/[0-9]+(@[0-9]+x)?(\.[a-z]+)?$|/tilejson\.json$")

# Probes and documentation, answered by every profile.
SHARED_PATHS = frozenset({"/health", "/version", "/docs", "/redoc", "/openapi.json"})


def profile_for(path: str) -> Profile:
    if RASTER_PATH.search(path):
        return Profile.raster
    if TILE_PATH.search(path):
        return Profile.tiles
    return Profile.api


def active_profiles(value: Optional[str] = None) -> frozenset[Profile]:
    """The profiles named by `value` or `APP_PROFILE`; every profile when unset."""
    if value is None:
        value = environ.get("APP_PROFILE", "")
    names = [name.strip() for name in value.split(",") if name.strip()]
    if not names:
        return frozenset(Profile)
    return frozenset(Profile(name) for name in names)


class ProfileGuard:
    """Refuses requests for other profiles' paths, so a misroute is visible."""

    def __init__(self, app: ASGIApp, profiles: Iterable[Profile]):
        self.app = app
        self.profiles = frozenset(profiles)

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http" or self._answers(scope["path"]):
            await self.app(scope, receive, send)
            return
        profile = profile_for(scope["path"]).value
        response = PlainTextResponse(
            f"This server does not answer {profile} routes", status_code=421
        )
        await response(scope, receive, send)

    def _answers(self, path: str) -> bool:
        if path in SHARED_PATHS:
            return True
        return profile_for(path) in self.profiles
