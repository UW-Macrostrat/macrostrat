# API gateway changelog

## [Unreleased]

## [1.3.0] - 2026-12-14

- Removed `tiles.vcl` and `GATEWAY_VCL`: every environment caches tiles in the gateway's own Varnish
- `MACROSTRAT_TILESERVER_LEGACY_HOST` no longer defaults to `MACROSTRAT_TILESERVER_HOST`

## [1.2.0] - 2026-12-09

- One cache for `/api` and the tile host, with separate `tiles` and `api` storages (`VARNISH_TILE_SIZE`)
- The tile host is rewritten to API v3 in `tiles.caddy`, so a tile has one cache entry across both hosts; only the tileserver's routes are served there, other paths get a 404
- Render throttle, high-zoom bypass and tile lifetime apply to tile routes under `/api/v3` too
- The throttle counts the client Caddy names in `X-Gateway-Client` (`trusted_proxies`, strict)
- New `MACROSTRAT_TILESERVER_LEGACY_HOST` and `GATEWAY_TILE_HOSTS`; `tiles.vcl` stays until the cluster retires the separate tile cache
- API v2's carto PNG route (`/api/v2/maps/burwell/emphasized/…`) goes through the cache, sharing the tile host's `/legacy-tiles` entries; `MACROSTRAT_TILESERVER_LEGACY_HOST` defaults to `MACROSTRAT_TILESERVER_HOST`, for deployments that set only the latter
- Each edge names where API v3 is served in `X-Forwarded-Prefix` (`/api/v3` on the main site, none on the tile host), replacing any client value; Varnish keys non-tile responses on it
- `MACROSTRAT_API_V3_TILES_HOST` and `MACROSTRAT_API_V3_RASTER_HOST` send those profiles to their own pods; both default to `MACROSTRAT_API_V3_HOST`
- Fix: tiles at zoom 20–24 were cached; every zoom above 14 now bypasses the cache, judged by the zoom segment alone

## [1.1.0] - 2026-11-20

- Tile cache answers 429 to clients over a per-client render limit; `TILE_THROTTLE_MODE=report` only marks them (`X-Throttle: would-deny`)

## [1.0.0]

- One image holding Caddy and Varnish with all gateway configuration, replacing the
  local-root Caddyfile and VCL and the cluster's ConfigMaps
- Shared API routes for the cluster and the local stack; the local stack now runs
  the API cache
- Tile VCL backends come from the environment; local `.mvt` tiles go to the core
  tileserver, as deployed
- The PostgREST trailing-slash redirect keeps the `/api` prefix
- `/api/gateway/version` reports the build
