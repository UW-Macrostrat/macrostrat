# Legacy tileserver changelog

## [Unreleased]

## [3.3.0] - 2026-12-17

- Image tiles draw faint contacts at every zoom, from unit edges, and no longer show pale seams between units
- Image tiles are palette PNGs, about a quarter of the size
- An image tile no map covers is a 404 rather than an empty image (compilation mode)
- Water stays clear of contact lines; needs the updated `tile_layers.carto_image_units`, applied after this version is deployed

## [3.2.1] - 2026-12-14

- Updated Dockerfiles for quicker cached rebuilds
- Image tiles draw only the line types the web map draws (no contacts or map boundaries), with faint grey unit outlines fading in from z10, kept off tile edges; compilation mode needs the updated `tile_layers.carto_image_lines`

## [3.2.0] - 2026-11-03

- Image tiles follow `CARTO_BUILD=compilation`, replacing `LEGACY_CARTO_FROM_COMPILATION`, which is no longer read

## [3.1.0] - 2026-10-22

- Reads and writes the generational tile cache (`tile-cache-generations` migration;
  deploy before it is applied)
- A failing tile-cache lookup or write serves the tile uncached instead of failing it

## [3.0.0] - 2026-10-19

- The `X-Macrostrat-Sources` lookup uses the face index; it scanned every face, ~3.5 s per uncached tile
- Image tiles draw the legacy `carto.*` build unless `LEGACY_CARTO_FROM_COMPILATION` is set; set, carto's member is resolved per render, not at startup
- `/version` reports the running build; `/health` answers 503 when the database does not. On the tiles host: `/legacy/version`, `/legacy/health`
- Built on Debian bookworm with Debian's Mapnik; the image build renders a test tile
- Cached tiles store the maps they draw; needs `tile_cache.tile.sources`
