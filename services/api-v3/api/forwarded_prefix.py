"""The public prefix the gateway serves this app under, for absolute URLs.

One process answers several public addresses: `/api/v3/…` on the main site, the
tile host at its root, `/tiles/…` locally. The gateway names the one a request
came through in `X-Forwarded-Prefix`; mounting the request there (the ASGI
`root_path`) puts it into `request.base_url` and `url_for`, so TileJSON and
similar responses point back at the address they were fetched from.
"""

import re

from starlette.types import ASGIApp, Receive, Scope, Send

__all__ = ["ForwardedPrefix"]

HEADER = b"x-forwarded-prefix"
# Path segments only, so a forged value cannot point URLs at another host.
VALID = re.compile(r"^(/[A-Za-z0-9._~-]+)+$")


class ForwardedPrefix:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] in ("http", "websocket"):
            prefix = _prefix(scope)
            if prefix:
                root = scope.get("root_path", "")
                scope = {
                    **scope,
                    "root_path": root + prefix,
                    # ASGI paths include the root path; routing strips it again.
                    "path": root + prefix + scope["path"][len(root) :],
                }
        await self.app(scope, receive, send)


def _prefix(scope: Scope) -> str:
    for name, value in scope["headers"]:
        if name == HEADER:
            prefix = value.decode("latin-1").rstrip("/")
            return prefix if VALID.match(prefix) else ""
    return ""
