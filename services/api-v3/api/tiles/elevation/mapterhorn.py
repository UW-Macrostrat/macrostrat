"""Elevation read from Mapterhorn's public terrain tiles.

Mapterhorn (https://mapterhorn.com) composites national lidar over Copernicus
GLO-30 into one Web Mercator pyramid of 512 px Terrarium WebP tiles. Its depth
varies by place: z12 where only GLO-30 covers the land, z16–17 over lidar, z5
over the deep ocean. Every tile's parents exist, so the deepest tile at a point
is found by binary search over zooms, and a 404 means "coarser here".

The sea is stored as exactly 0, as in SRTM, so 0 is read as "no land value"
and the caller fills it from GEBCO. Land below sea level is negative and kept.

Values are Web Mercator resamplings of the source surveys, so a read here is
interpolated twice. Mapterhorn does not document a single vertical datum.
"""

import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from typing import Optional
from warnings import catch_warnings, simplefilter

import httpx
import numpy
from rasterio.errors import NotGeoreferencedWarning
from rasterio.io import MemoryFile

MAPTERHORN_TILES = "https://tiles.mapterhorn.com/{z}/{x}/{y}.webp"

TILE_SIZE = 512
# The deepest tiles seen (Swiss lidar); each place's own depth is searched.
MAX_ZOOM = 18
# Decoded tiles are 1 MB each (float32, 512 × 512).
CACHE_TILES = 64
FETCH_THREADS = 8

EARTH_CIRCUMFERENCE = 40_075_016.686


class MapterhornUnavailable(Exception):
    """Mapterhorn answered with something other than a tile or a 404."""


@dataclass
class MapterhornSample:
    value: Optional[float]
    # The zoom the value was read at; None where no tile holds land.
    zoom: Optional[int]


def resolution_for_zoom(zoom: int, latitude: float = 0.0) -> float:
    """Metres per pixel of a 512 px tile at `zoom`."""
    return (
        EARTH_CIRCUMFERENCE * math.cos(math.radians(latitude)) / (TILE_SIZE * 2**zoom)
    )


def zoom_for_resolution(resolution: float, latitude: float = 0.0) -> int:
    """The 512 px tile zoom whose pixels are closest to `resolution` metres."""
    exact = math.log2(resolution_for_zoom(0, latitude) / resolution)
    return int(min(MAX_ZOOM, max(0, round(exact))))


def _pixel(lng: float, lat: float, zoom: int) -> tuple[int, int, int, int]:
    """Tile column and row, and the pixel within that tile, at `zoom`."""
    n = 2**zoom
    lat = max(min(lat, 85.05112878), -85.05112878)
    x = (lng + 180) / 360 * n
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n
    tx, ty = min(int(x), n - 1), min(int(y), n - 1)
    px = min(int((x - tx) * TILE_SIZE), TILE_SIZE - 1)
    py = min(int((y - ty) * TILE_SIZE), TILE_SIZE - 1)
    return tx, ty, px, py


class MapterhornElevation:
    def __init__(self, url: str = MAPTERHORN_TILES, client: httpx.Client = None):
        self.url = url
        # Mapterhorn refuses httpx's default User-Agent with a 403.
        self.client = client or httpx.Client(
            headers={"User-Agent": "Macrostrat elevation API (macrostrat.org)"},
            timeout=20,
            follow_redirects=True,
        )
        self._tile = lru_cache(maxsize=CACHE_TILES)(self._fetch)

    def _fetch(self, z: int, x: int, y: int) -> Optional[numpy.ndarray]:
        """A decoded tile in metres, or None where Mapterhorn has none."""
        try:
            response = self.client.get(self.url.format(z=z, x=x, y=y))
        except httpx.HTTPError as err:
            raise MapterhornUnavailable(str(err)) from err
        if response.status_code == 404:
            return None
        if response.status_code != 200:
            raise MapterhornUnavailable(
                f"Mapterhorn answered {response.status_code} for {z}/{x}/{y}"
            )
        with catch_warnings():
            simplefilter("ignore", NotGeoreferencedWarning)
            with MemoryFile(response.content) as memfile, memfile.open() as src:
                rgb = src.read(indexes=[1, 2, 3]).astype(numpy.float32)
        return rgb[0] * 256 + rgb[1] + rgb[2] / 256 - 32768

    def _deepest(self, lng: float, lat: float, zoom: int) -> int:
        """The finest zoom at or above `zoom` with a tile here."""
        if self._tile(zoom, *_pixel(lng, lat, zoom)[:2]) is not None:
            return zoom
        # z0 always exists; `hi` is known to be absent.
        lo, hi = 0, zoom
        while hi - lo > 1:
            mid = (lo + hi) // 2
            if self._tile(mid, *_pixel(lng, lat, mid)[:2]) is not None:
                lo = mid
            else:
                hi = mid
        return lo

    def point(self, lng: float, lat: float, zoom: int = MAX_ZOOM) -> MapterhornSample:
        zoom = self._deepest(lng, lat, zoom)
        tx, ty, px, py = _pixel(lng, lat, zoom)
        value = float(self._tile(zoom, tx, ty)[py, px])
        if value == 0 or not math.isfinite(value):
            return MapterhornSample(None, None)
        return MapterhornSample(value, zoom)

    def points(
        self, lngs: list[float], lats: list[float], zoom: int
    ) -> list[MapterhornSample]:
        """Many points at one zoom, their target tiles fetched concurrently."""
        tiles = {(zoom, *_pixel(x, y, zoom)[:2]) for x, y in zip(lngs, lats)}
        with ThreadPoolExecutor(FETCH_THREADS) as pool:
            list(pool.map(lambda t: self._tile(*t), tiles))
        return [self.point(x, y, zoom) for x, y in zip(lngs, lats)]
