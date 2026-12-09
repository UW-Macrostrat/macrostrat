---
api-gateway: minor
---

- API v2's carto PNG route (`/api/v2/maps/burwell/emphasized/…`) goes through the cache, sharing the tile host's `/legacy-tiles` entries; `MACROSTRAT_TILESERVER_LEGACY_HOST` defaults to `MACROSTRAT_TILESERVER_HOST`, for deployments that set only the latter
