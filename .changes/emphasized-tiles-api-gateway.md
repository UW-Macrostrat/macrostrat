---
api-gateway: minor
---

- API v2's carto PNG route (`/api/v2/maps/burwell/emphasized/…`) goes through the cache, sharing the tile host's `/legacy-tiles` entries; `MACROSTRAT_TILESERVER_HOST` is no longer read
