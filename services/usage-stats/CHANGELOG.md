# Usage stats changelog

## [Unreleased]

## [1.2.0] - 2026-12-09

- Count tiles requested from the main site (`/api/v3/carto…`, `/api/v2/maps/burwell/emphasized/…`) under layers that keep their address prefix

## [1.1.0] - 2026-11-30

- The counted request hosts are set by `USAGE_STATS_TILE_HOSTS` and `USAGE_STATS_API_HOSTS`, so an instance can count its own traffic

## [1.0.0] - 2026-11-20

- The image carries its build in `MACROSTRAT_*` environment variables
- Tag clients that send over 20,000 tiles an hour as bots, counting IPv6 clients by /64
- Requests the tile render limit refused (429) are left out of tile counts and recorded per client and day in `tileserver_throttled_clients`, with report-mode `would-deny` marks
