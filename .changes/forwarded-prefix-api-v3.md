---
api-v3: patch
---

- Absolute URLs, such as TileJSON's tile templates, carry the public prefix the gateway names in `X-Forwarded-Prefix`, so `/api/v3/…/tilejson.json` points at `/api/v3/…` tiles
