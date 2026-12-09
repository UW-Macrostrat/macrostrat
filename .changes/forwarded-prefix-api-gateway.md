---
api-gateway: patch
---

- Each edge names where API v3 is served in `X-Forwarded-Prefix` (`/api/v3` on the main site, none on the tile host), replacing any client value; Varnish keys non-tile responses on it
