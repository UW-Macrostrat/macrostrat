from os import environ
from typing import Optional

from fastapi import Request
from mapnik import Box2d, Image, render
from morecantile import tms

from macrostrat.tileserver_utils import CachedTileArgs, RenderedTile
from macrostrat.utils import get_logger

from .pool import MapnikMapPool

log = get_logger(__name__)

db_url = environ.get("DATABASE_URL")

# Cached for a tile no map covers; the route answers it with a 404.
NO_MAP_TILE = RenderedTile(b"")

# Octree keeps unit colors closer than Mapnik's default quantizer.
IMAGE_FORMAT = "png8:m=o"


# The maps a raster tile draws, as the vector route names them in
# `X-Macrostrat-Sources`: resolved maps whose faces meet the tile envelope.
# Asked once per render; the cache keeps the answer beside the tile. The envelope
# is computed once, as in `faces.sql`: `geographic_envelope` is volatile, so
# inline it is evaluated per row and the face index goes unused.
SOURCES_QUERY = """
WITH tile AS (
  SELECT tile_layers.geographic_envelope($1, $2, $3, 0.01) AS bbox
)
SELECT array_agg(m.map_id ORDER BY m.map_id)
FROM (
  SELECT DISTINCT mf.map_id
  FROM map_bounds_topology.map_face mf
  JOIN tile ON ST_Intersects(mf.geometry, tile.bbox)
  WHERE mf.map_layer = (
      SELECT map_bounds.face_layer_for(map_bounds.resolve_source('carto'), $3)
    )
) m
WHERE map_bounds.has_content(m.map_id)
"""


async def tile_sources(request: Request, tile) -> Optional[list]:
    """The maps a compilation tile draws; the legacy build names none."""
    if not request.app.state.carto_from_compilation:
        return None
    async with request.app.state.pool.acquire() as conn:
        return await conn.fetchval(SOURCES_QUERY, tile.x, tile.y, tile.z)


async def get_image_tile(request: Request, args: CachedTileArgs) -> RenderedTile:
    pool: MapnikMapPool = request.app.state.map_pool
    tile = args.tile
    sources = await tile_sources(request, tile)
    if request.app.state.carto_from_compilation and not sources:
        return NO_MAP_TILE

    scale = request.app.state.bands.scale_for_zoom(tile.z)

    # TODO: tune PostGIS data sources
    # https://github.com/mapnik/mapnik/wiki/PostGIS

    async with pool.map_context(scale) as _map:
        content = render_tile(_map, tile)
    return RenderedTile(content, sources)


def render_tile(_map, tile) -> bytes:
    """Draw one Web Mercator tile of a Mapnik map as a 512 px PNG."""
    quad = tms.get("WebMercatorQuad")
    bbox = quad.xy_bounds(tile)
    _map.zoom_to_box(Box2d(bbox.left, bbox.top, bbox.right, bbox.bottom))

    im = Image(512, 512)
    render(_map, im, 2)
    return im.tostring(IMAGE_FORMAT)
