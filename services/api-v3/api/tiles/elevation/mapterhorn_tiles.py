"""Mapterhorn's terrain as a titiler layer, with GEBCO from the index under the sea.

A rio-tiler reader over Mapterhorn's tiles, served by titiler's own tile
factory, so `?algorithm=terrainrgb`, `?rescale=`, `?colormap_name=` and the
contour route render it exactly as they render the index's mosaic. That is
what lets the topography page switch its whole picture between the two.

A tile past a place's depth is a 404, as it is from Mapterhorn: the map then
draws the parent it already holds, magnified, and the server never searches
for it. So is a tile wholly at sea past GEBCO's own zoom. Only contours
magnify server-side, since a vector tile that 404s is drawn empty. The sea,
stored as 0, is read as nodata before warping, so it never blends into the
coast, and is filled from GEBCO's tile of the same extent.
"""

import math
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

import attr
import numpy
from attrs import define
from fastapi import HTTPException
from morecantile import Tile
from rasterio.crs import CRS
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.warp import reproject
from rio_tiler.constants import WGS84_CRS
from rio_tiler.errors import EmptyMosaicError, NoAssetFoundError, TileOutsideBounds
from rio_tiler.io.base import BaseReader
from rio_tiler.models import ImageData, Info, PointData
from titiler.core.factory import TilerFactory

from .mapterhorn import FETCH_THREADS, MAX_ZOOM, TILE_SIZE, MapterhornElevation

WEB_MERCATOR = CRS.from_epsg(3857)
ORIGIN = 20037508.342789244


def _tile_bounds(z: int, x: int, y: int) -> tuple[float, float, float, float]:
    size = 2 * ORIGIN / 2**z
    return (
        -ORIGIN + x * size,
        ORIGIN - (y + 1) * size,
        -ORIGIN + (x + 1) * size,
        ORIGIN - y * size,
    )


def _tiles_over(bounds, zoom: int) -> list[tuple[int, int, int]]:
    """The tiles at `zoom` that a Web Mercator extent touches."""
    n = 2**zoom
    size = 2 * ORIGIN / n
    xmin, ymin, xmax, ymax = bounds
    # Nudged inward, so an extent that ends on a tile edge doesn't take the next.
    eps = size * 1e-9
    x0 = max(0, math.floor((xmin + ORIGIN) / size))
    x1 = min(n - 1, math.floor((xmax - eps + ORIGIN) / size))
    y0 = max(0, math.floor((ORIGIN - ymax) / size))
    y1 = min(n - 1, math.floor((ORIGIN - ymin - eps) / size))
    return [(zoom, x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)]


@attr.s
class MapterhornReader(BaseReader):
    """Read Mapterhorn as one global raster. Bound to its sources by `bind`."""

    source: MapterhornElevation = None
    index: Any = None
    gebco_layer: str = "gebco-2023"
    # Whether tiles past Mapterhorn's or GEBCO's resolution are magnified
    # server-side rather than 404s.
    magnify: bool = False
    _gebco_maxzoom: Optional[int] = None

    minzoom: int = attr.ib(init=False, default=0)
    maxzoom: int = attr.ib(init=False, default=MAX_ZOOM)

    def __attrs_post_init__(self):
        self.bounds = (-180.0, -85.051129, 180.0, 85.051129)
        self.crs = WGS84_CRS

    @classmethod
    def bind(
        cls,
        source: MapterhornElevation,
        index,
        gebco_layer: str,
        magnify: bool = False,
    ):
        """A reader class titiler can construct from a path alone."""
        return type(
            "BoundMapterhornReader",
            (cls,),
            dict(
                source=source,
                index=index,
                gebco_layer=gebco_layer,
                magnify=magnify,
            ),
        )

    def _deepest_tile(self, z: int, x: int, y: int) -> tuple[int, int, int]:
        """This tile, or its nearest ancestor that Mapterhorn holds."""
        if self.source._tile(z, x, y) is not None:
            return z, x, y
        # z0 always exists; depth `hi` is known to be present, `lo` absent.
        lo, hi = 0, z
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self.source._tile(mid, x >> (z - mid), y >> (z - mid)) is not None:
                lo = mid
            else:
                hi = mid
        return lo, x >> (z - lo), y >> (z - lo)

    def _warp(self, bounds, width: int, height: int, zoom: int, resampling):
        """Elevation over a Web Mercator extent, NaN at sea."""
        wanted = _tiles_over(bounds, zoom)
        with ThreadPoolExecutor(FETCH_THREADS) as pool:
            found = list(pool.map(lambda t: self.source._tile(*t), wanted))
        if self.magnify:
            sources = sorted({self._deepest_tile(*t) for t in wanted})
        elif all(tile is not None for tile in found):
            sources = wanted
        else:
            raise HTTPException(404, "Mapterhorn has no tile this deep here")

        dst = numpy.full((height, width), numpy.nan, dtype=numpy.float32)
        dst_transform = from_bounds(*bounds, width, height)
        # Coarsest first, so finer tiles are written over their ancestors.
        for z, x, y in sources:
            tile = self.source._tile(z, x, y)
            src = numpy.where(tile == 0, numpy.nan, tile).astype(numpy.float32)
            reproject(
                src,
                dst,
                src_transform=from_bounds(*_tile_bounds(z, x, y), TILE_SIZE, TILE_SIZE),
                src_crs=WEB_MERCATOR,
                src_nodata=numpy.nan,
                dst_transform=dst_transform,
                dst_crs=WEB_MERCATOR,
                dst_nodata=numpy.nan,
                init_dest_nodata=False,
                resampling=resampling,
            )
        return dst

    def _gebco_native_zoom(self) -> int:
        """The deepest zoom GEBCO's rasters serve unmagnified, read once."""
        cls = type(self)
        if cls._gebco_maxzoom is None:
            extent = None
            if self.index is not None:
                extent = self.index.layer_extent([self.gebco_layer])
            cls._gebco_maxzoom = getattr(extent, "maxzoom", None) or MAX_ZOOM
        return cls._gebco_maxzoom

    def _gebco_tile(self, x, y, z, **options) -> Optional[numpy.ndarray]:
        if self.index is None:
            return None
        from macrostrat.raster_layers import PGRasterMosaic

        try:
            with PGRasterMosaic([self.gebco_layer], index=self.index) as mosaic:
                image, _ = mosaic.tile(x, y, z, **options)
        except (NoAssetFoundError, EmptyMosaicError, TileOutsideBounds):
            return None
        return image.array[0].astype(numpy.float32).filled(numpy.nan)

    def tile(
        self,
        tile_x: int,
        tile_y: int,
        tile_z: int,
        tilesize: Optional[int] = None,
        buffer: Optional[float] = None,
        resampling_method: str = "nearest",
        reproject_method: str = "nearest",
        **kwargs: Any,
    ) -> ImageData:
        # titiler sends None for "the grid's own": 256 px for WebMercatorQuad.
        tilesize = tilesize or self.tms.matrix(tile_z).tileWidth
        buffer = buffer or 0
        xmin, ymin, xmax, ymax = self.tms.xy_bounds(Tile(tile_x, tile_y, tile_z))
        pad = buffer * (xmax - xmin) / tilesize
        bounds = (xmin - pad, ymin - pad, xmax + pad, ymax + pad)
        size = int(tilesize + 2 * buffer)
        # Mapterhorn's tiles are 512 px: read the zoom whose pixels match these.
        zoom = tile_z + round(math.log2(tilesize / TILE_SIZE))
        zoom = min(MAX_ZOOM, max(0, zoom))

        data = self._warp(bounds, size, size, zoom, Resampling[reproject_method])
        sea = numpy.isnan(data)
        if sea.all() and not self.magnify and tile_z > self._gebco_native_zoom():
            raise HTTPException(404, "GEBCO is no finer here than at a lower zoom")
        if sea.any():
            gebco = self._gebco_tile(
                tile_x,
                tile_y,
                tile_z,
                tilesize=tilesize,
                buffer=buffer,
                resampling_method=resampling_method,
                reproject_method=reproject_method,
            )
            if gebco is not None:
                data[sea] = gebco[sea]

        return ImageData(
            numpy.ma.masked_invalid(data)[numpy.newaxis],
            bounds=bounds,
            crs=WEB_MERCATOR,
            band_names=["elevation"],
        )

    def point(self, lon: float, lat: float, **kwargs: Any) -> PointData:
        value = self.source.point(lon, lat).value
        if value is None and self.index is not None:
            from macrostrat.raster_layers import sample_point

            value = sample_point(self.index, [self.gebco_layer], lon, lat).value
        array = numpy.ma.masked_invalid([numpy.nan if value is None else value])
        return PointData(
            array,
            band_names=["elevation"],
            band_descriptions=["elevation"],
            coordinates=(lon, lat),
            crs=WGS84_CRS,
        )

    def info(self) -> Info:
        # titiler's TileJSON reads the band and data type from here.
        return Info(
            bounds=self.bounds,
            crs=self.crs.to_string(),
            band_metadata=[("b1", {})],
            band_descriptions=[("b1", "elevation")],
            dtype="float32",
            nodata_type="Nodata",
        )

    def statistics(self, *args, **kwargs):
        raise NotImplementedError

    def part(self, *args, **kwargs):
        raise NotImplementedError

    def preview(self, *args, **kwargs):
        raise NotImplementedError

    def feature(self, *args, **kwargs):
        raise NotImplementedError


def _mapterhorn_path() -> str:
    return "mapterhorn"


@define(kw_only=True)
class MapterhornTilerFactory(TilerFactory):
    """Only what the reader can answer: tiles, TileJSON and points."""

    def register_routes(self):
        self.tile()
        self.tilejson()
        self.point()


def mapterhorn_tile_router(
    source: MapterhornElevation, index, gebco_layer: str, prefix: str = ""
):
    from ..rasters.contours import add_contour_route

    factory = MapterhornTilerFactory(
        reader=MapterhornReader.bind(source, index, gebco_layer),
        path_dependency=_mapterhorn_path,
        # So TileJSON's tile URLs carry the prefix the router is mounted at.
        router_prefix=prefix,
    )
    add_contour_route(
        factory,
        source=MapterhornReader.bind(source, index, gebco_layer, magnify=True),
    )
    return factory.router
