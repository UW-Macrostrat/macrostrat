"""The global topography surface: terrain height and bathymetry at a point or along a line.

Two routes, `GET /surfaces/global-topography/point/{lng},{lat}` and
`GET /surfaces/global-topography/profile`, over two interchangeable backends:

- **cog** — `macrostrat.raster_layers.sample_point` / `sample_line` over the
  `raster_layers` index: choose the rasters closest to the requested scale, read
  one decimated window per raster, decide validity by the mask so that neither
  a NaN nor SRTM's ocean-as-zero ever reaches a client as a height.
- **legacy** — the two SQL queries of the `elevation` Postgres database, exactly
  as `v2/elevation.ts` runs them today (`elevation/legacy.py`).
- **mapterhorn** — Mapterhorn's public terrain tiles (`elevation/mapterhorn.py`),
  with GEBCO from the index wherever they hold sea. For comparison only: never
  chosen unless asked for.

Which one answers is decided per environment, not per deploy: the COG backend
is used as soon as the index holds an elevation layer, and the legacy backend
until then, wherever `ELEVATION_DATABASE_URL` points at the old database. With
neither, the routes answer 503 rather than a null that reads as "no coverage". That
is what lets the legacy API switch to this service *before* any COG layer
exists, with identical answers, and each environment migrate by registering
layers. `?backend=cog|legacy` forces one, which is how parity is checked: two
answers from one server.

A surface is a named horizon whose value is an elevation in metres, so the
path names the horizon and every surface answers in the same shape; global
topography is the first. Each of its index layers can still be viewed alone at
`/rasters/layer/<slug>`.

The data is public (OpenTopography's SRTM products), so the routes are not
behind a delegated-token scope, unlike the `/rasters/*` mosaics.
"""

import math
from os import environ
from time import monotonic
from typing import Literal, Optional

import numpy
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query, Response
from pydantic import BaseModel

from macrostrat.utils import get_logger

from ..sync_engine import sync_engine
from .legacy import LEGACY_TABLES, LegacyElevation, LegacySample
from .mapterhorn import (
    MAPTERHORN_TILES,
    MapterhornElevation,
    MapterhornUnavailable,
)
from .mapterhorn import MAX_ZOOM as MAPTERHORN_MAX_ZOOM
from .mapterhorn import resolution_for_zoom as mapterhorn_resolution
from .mapterhorn import zoom_for_resolution as mapterhorn_zoom

log = get_logger(__name__)

__all__ = [
    "ELEVATION_LAYERS",
    "TOPOGRAPHY_PREFIX",
    "register_elevation_routes",
    "build_elevation_router",
    "supports_elevation",
]

# The indexed layers composited for elevation, finest first. Registered by the
# `Topography` pipeline in `data-integration`: Copernicus GLO-30 (all land, poles
# included) over SRTM GL1 (fills any unreleased Copernicus tile), both with the
# sea stored as 0 and masked by a nodata override, over GEBCO 2023 (15 arcsec,
# global topography *and* bathymetry, overviews intact to ~30 km). Layer order
# is the outer priority key; the scale window decides within it.
ELEVATION_LAYERS = ["cop30", "srtm-gl1", "gebco-2023"]
# Where the Mapterhorn backend holds sea.
GEBCO_LAYER = "gebco-2023"
EARTH_RADIUS = 6_371_008.8

TOPOGRAPHY_PREFIX = "/surfaces/global-topography"
# Mapterhorn's tiles, rendered like an index layer's.
MAPTERHORN_TILES_PREFIX = "/rasters/mapterhorn"

# The legacy service sampled 201 points; a client may ask for more, within
# reason. Windows are read at the sample spacing, so cost grows with samples.
DEFAULT_SAMPLES = 201
MAX_SAMPLES = 2000
# Read rasters only at or above their minzoom, as the tile routes do: native
# reads. With 3, 2000 samples over 6,000 km opened 94 COP30 tiles.
ZOOM_TOLERANCE = 0

# How long "does the index hold an elevation layer?" is remembered. Registering
# a layer is a rare, deliberate act, and this is checked on every request.
READINESS_TTL = 60.0

Backend = Literal["cog", "legacy", "mapterhorn"]


def supports_elevation() -> bool:
    """Whether the installed raster libraries carry the sampling primitives.

    The COG backend needs `macrostrat.raster_layers` 0.4 or later. On an older
    release the service still mounts if the legacy database is configured, so
    the library, this service and the legacy API can be upgraded in any order.
    """
    try:
        from macrostrat.raster_layers import sample_line, sample_point  # noqa: F401
    except ImportError:
        return False
    return True


# -- Response models -----------------------------------------------------------


class ElevationSource(BaseModel):
    """Which raster answered, and roughly how finely."""

    # An index layer, or `legacy` for the Postgres raster database.
    layer: str
    raster: Optional[str] = None
    # Approximate native ground sample distance in metres.
    resolution: Optional[float] = None


class ElevationPoint(BaseModel):
    lng: float
    lat: float
    # Metres above the geoid (EGM96 for both SRTM products); null where no
    # dataset covers the point, and so is `source`. Explicit nulls rather than
    # absent keys, so a client can tell "no coverage" from "old server".
    elevation: Optional[float]
    source: Optional[ElevationSource] = None
    backend: Backend


class ProfileSample(BaseModel):
    lng: float
    lat: float
    # Metres along the line from its start.
    distance: float
    elevation: Optional[float]
    source: Optional[ElevationSource] = None


class ElevationProfile(BaseModel):
    samples: list[ProfileSample]
    # Great-circle length of the line and spacing between samples, in metres.
    length: float
    spacing: float
    # The ground sample distance the reads were made at, in metres. None for
    # the legacy backend, which reads native pixels.
    resolution: Optional[float]
    # Every raster that answered, in read order.
    sources: list[ElevationSource]
    backend: Backend


# -- Backend selection -----------------------------------------------------------


class ElevationBackends:
    """The implementations, and the rule for choosing between them.

    Automatic selection prefers the index as soon as it holds any elevation
    layer, and falls back to the legacy database while it does not. Readiness
    is one small query, remembered for `READINESS_TTL`. An index without
    elevation layers is not a backend. Mapterhorn is only ever asked for, and
    needs the index for GEBCO under the sea.
    """

    def __init__(
        self,
        index=None,
        legacy: Optional[LegacyElevation] = None,
        layers=None,
        mapterhorn: Optional[MapterhornElevation] = None,
    ):
        self.index = index
        self.legacy = legacy
        self.mapterhorn = mapterhorn
        self.layers = list(layers or ELEVATION_LAYERS)
        self._ready: Optional[bool] = None
        self._ready_until = 0.0

    @property
    def available(self) -> list[str]:
        found = []
        if self.cog_ready():
            found.append("cog")
        if self.legacy is not None:
            found.append("legacy")
        if self.mapterhorn is not None and self.cog_ready():
            found.append("mapterhorn")
        return found

    def cog_ready(self) -> bool:
        """Whether the index holds at least one of the elevation layers."""
        if self.index is None:
            return False
        now = monotonic()
        if self._ready is None or now > self._ready_until:
            registered = {layer.slug for layer in self.index.layers()}
            self._ready = any(slug in registered for slug in self.layers)
            self._ready_until = now + READINESS_TTL
        return self._ready

    def choose(self, requested: Optional[Backend]) -> Backend:
        if requested is not None:
            if requested not in self.available:
                raise HTTPException(
                    status_code=503,
                    detail=f"The {requested} elevation backend is not configured here"
                    + self._missing_layers(),
                )
            return requested
        if self.cog_ready():
            return "cog"
        if self.legacy is not None:
            return "legacy"
        raise HTTPException(
            status_code=503,
            detail="No elevation backend is configured" + self._missing_layers(),
        )

    def _missing_layers(self) -> str:
        if self.index is None:
            return ""
        return (
            ": the raster index holds none of the elevation layers "
            f"({', '.join(self.layers)})"
        )


def _legacy_source(sample: LegacySample) -> Optional[ElevationSource]:
    if sample.table is None:
        return None
    return ElevationSource(
        layer="legacy", raster=sample.table, resolution=LEGACY_TABLES.get(sample.table)
    )


# -- Routes --------------------------------------------------------------------


def build_elevation_router(
    index=None,
    legacy: Optional[LegacyElevation] = None,
    layers: Optional[list[str]] = None,
    mapterhorn: Optional[MapterhornElevation] = None,
) -> APIRouter:
    """The two elevation routes, over whichever backends are given."""
    backends = ElevationBackends(index, legacy, layers, mapterhorn)
    router = APIRouter()

    if index is not None:
        from macrostrat.raster_index import resolution_for_zoom
        from macrostrat.raster_layers import sample_line, sample_point

    def _cog_source(asset, latitude: float) -> Optional[ElevationSource]:
        if asset is None:
            return None
        resolution = None
        if asset.maxzoom is not None:
            resolution = round(resolution_for_zoom(asset.maxzoom, latitude=latitude), 1)
        return ElevationSource(
            layer=asset.layer, raster=asset.slug, resolution=resolution
        )

    def _asset_count(response: Response, assets) -> None:
        # Same header as the tile routes: what the read cost, in files.
        response.headers["X-Asset-Count"] = str(sum(a is not None for a in assets))

    def _mapterhorn_source(zoom: int, latitude: float) -> ElevationSource:
        return ElevationSource(
            layer="mapterhorn",
            raster=f"z{zoom}",
            resolution=round(mapterhorn_resolution(zoom, latitude), 1),
        )

    def _mapterhorn_point(
        lng: float, lat: float, resolution: Optional[float]
    ) -> ElevationPoint:
        zoom = MAPTERHORN_MAX_ZOOM
        if resolution is not None:
            zoom = mapterhorn_zoom(resolution, lat)
        try:
            sample = mapterhorn.point(lng, lat, zoom)
        except MapterhornUnavailable as err:
            raise HTTPException(status_code=502, detail=str(err))
        if sample.value is not None:
            return ElevationPoint(
                lng=lng,
                lat=lat,
                elevation=sample.value,
                source=_mapterhorn_source(sample.zoom, lat),
                backend="mapterhorn",
            )
        sea = sample_point(
            index,
            [GEBCO_LAYER],
            lng,
            lat,
            resolution=resolution,
            zoom_tolerance=ZOOM_TOLERANCE,
        )
        return ElevationPoint(
            lng=lng,
            lat=lat,
            elevation=sea.value,
            source=_cog_source(sea.source, lat),
            backend="mapterhorn",
        )

    def _mapterhorn_profile(start, end, samples: int) -> ElevationProfile:
        """Mapterhorn at the sample spacing, GEBCO only if a sample lands in sea.

        Points as `sample_line` places them, so its GEBCO samples line up by index.
        """
        lngs = numpy.linspace(start[0], end[0], samples).tolist()
        lats = numpy.linspace(start[1], end[1], samples).tolist()
        distances = [_haversine(*start, x, y) for x, y in zip(lngs, lats)]
        length = distances[-1]
        spacing = length / (samples - 1)
        mid_lat = (start[1] + end[1]) / 2
        zoom = MAPTERHORN_MAX_ZOOM
        if spacing > 0:
            zoom = mapterhorn_zoom(spacing, mid_lat)
        try:
            land = mapterhorn.points(lngs, lats, zoom)
        except MapterhornUnavailable as err:
            raise HTTPException(status_code=502, detail=str(err))

        sea = None
        if any(s.value is None for s in land):
            sea = sample_line(
                index,
                [GEBCO_LAYER],
                start,
                end,
                samples=samples,
                zoom_tolerance=ZOOM_TOLERANCE,
            )

        rows = []
        sources: dict[str, ElevationSource] = {}
        for i, (x, y, sample) in enumerate(zip(lngs, lats, land)):
            value = sample.value
            source = None
            if value is not None:
                source = _mapterhorn_source(sample.zoom, y)
            elif sea is not None:
                value = sea.samples[i].value
                source = _cog_source(sea.samples[i].source, y)
            if source is not None:
                sources.setdefault(source.raster, source)
            rows.append(
                ProfileSample(
                    lng=x,
                    lat=y,
                    distance=round(distances[i], 1),
                    elevation=value,
                    source=source,
                )
            )
        return ElevationProfile(
            samples=rows,
            length=round(length, 1),
            spacing=round(spacing, 1),
            resolution=round(mapterhorn_resolution(zoom, mid_lat), 1),
            sources=list(sources.values()),
            backend="mapterhorn",
        )

    backend_param = Query(
        None,
        description=(
            "Force a backend: `cog` (the raster index), `legacy` (the elevation "
            "Postgres database) or `mapterhorn` (Mapterhorn's terrain tiles, with "
            "GEBCO from the index under the sea). By default the index answers "
            "once it holds an elevation layer, and the legacy database until then; "
            "`mapterhorn` is only used when asked for."
        ),
    )

    @router.get(
        "/point/{lng},{lat}",
        response_model=ElevationPoint,
        summary="Elevation at a point",
    )
    def point(
        response: Response,
        lng: float = Path(description="Longitude, WGS84", ge=-180, le=180),
        lat: float = Path(description="Latitude, WGS84", ge=-90, le=90),
        resolution: Optional[float] = Query(
            None,
            gt=0,
            description=(
                "Target ground sample distance in metres. Chooses the dataset "
                "closest to that scale rather than the finest available "
                "(raster index only)."
            ),
        ),
        backend: Optional[Backend] = backend_param,
    ):
        """Terrain height or water depth at a point, with the raster that supplied it.

        The finest dataset covering the point is read first; a masked pixel
        (nodata, or SRTM's ocean-as-zero) falls through to the next. `elevation`
        is null where nothing covers the point.
        """
        chosen = backends.choose(backend)
        if chosen == "mapterhorn":
            return _mapterhorn_point(lng, lat, resolution)
        if chosen == "legacy":
            sample = legacy.point(lng, lat)
            return ElevationPoint(
                lng=lng,
                lat=lat,
                elevation=sample.value,
                source=_legacy_source(sample),
                backend=chosen,
            )
        sample = sample_point(
            index,
            backends.layers,
            lng,
            lat,
            resolution=resolution,
            zoom_tolerance=ZOOM_TOLERANCE,
        )
        # Undercounts a fall-through: `sample_point` reports only the answering raster.
        _asset_count(response, [sample.source])
        return ElevationPoint(
            lng=lng,
            lat=lat,
            elevation=sample.value,
            source=_cog_source(sample.source, lat),
            backend=chosen,
        )

    @router.get(
        "/profile",
        response_model=ElevationProfile,
        summary="Elevation along a line",
    )
    def profile(
        response: Response,
        start_lng: float = Query(ge=-180, le=180),
        start_lat: float = Query(ge=-90, le=90),
        end_lng: float = Query(ge=-180, le=180),
        end_lat: float = Query(ge=-90, le=90),
        samples: int = Query(
            DEFAULT_SAMPLES, ge=2, le=MAX_SAMPLES, description="Evenly spaced samples"
        ),
        backend: Optional[Backend] = backend_param,
    ):
        """Elevation at evenly spaced points from start to end.

        Points are interpolated linearly in longitude and latitude, in the order
        given; distances are great-circle, from the start. Not split at the
        antimeridian. Read at the sample spacing, so a long profile comes off a
        coarse dataset's overviews rather than every fine tile it crosses.
        """
        if abs(end_lng - start_lng) > 180:
            raise HTTPException(
                status_code=422, detail="Profiles are not split at the antimeridian"
            )
        chosen = backends.choose(backend)
        if chosen == "mapterhorn":
            return _mapterhorn_profile(
                (start_lng, start_lat), (end_lng, end_lat), samples
            )
        if chosen == "legacy":
            rows = legacy.profile((start_lng, start_lat), (end_lng, end_lat), samples)
            length = rows[-1].distance if rows else 0.0
            tables = []
            for row in rows:
                if row.table is not None and row.table not in tables:
                    tables.append(row.table)
            return ElevationProfile(
                samples=[
                    ProfileSample(
                        lng=r.lng,
                        lat=r.lat,
                        distance=round(r.distance, 1),
                        elevation=r.value,
                        source=_legacy_source(r),
                    )
                    for r in rows
                ],
                length=round(length, 1),
                spacing=round(length / max(samples - 1, 1), 1),
                resolution=None,
                sources=[
                    ElevationSource(
                        layer="legacy", raster=t, resolution=LEGACY_TABLES.get(t)
                    )
                    for t in tables
                ],
                backend=chosen,
            )

        result = sample_line(
            index,
            backends.layers,
            (start_lng, start_lat),
            (end_lng, end_lat),
            samples=samples,
            zoom_tolerance=ZOOM_TOLERANCE,
        )
        mid_lat = (start_lat + end_lat) / 2
        _asset_count(response, result.assets)
        return ElevationProfile(
            samples=[
                ProfileSample(
                    lng=s.lng,
                    lat=s.lat,
                    distance=round(s.distance, 1),
                    elevation=s.value,
                    source=_cog_source(s.source, s.lat),
                )
                for s in result.samples
            ],
            length=round(result.length, 1),
            spacing=round(result.spacing, 1),
            resolution=result.resolution,
            sources=[_cog_source(a, mid_lat) for a in result.assets],
            backend=chosen,
        )

    return router


def _haversine(x0: float, y0: float, x1: float, y1: float) -> float:
    """Great-circle distance in metres, as `sample_line` measures it."""
    p0, p1 = math.radians(y0), math.radians(y1)
    dp, dl = p1 - p0, math.radians(x1 - x0)
    a = math.sin(dp / 2) ** 2 + math.cos(p0) * math.cos(p1) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS * math.asin(math.sqrt(a))


def register_elevation_routes(
    app: FastAPI,
    database_url: Optional[str] = None,
    legacy_url: Optional[str] = None,
) -> bool:
    """Mount the global topography surface. Returns whether it was.

    `database_url` is the raster index (`DATABASE_URL`); `legacy_url` the old
    `elevation` database (`ELEVATION_DATABASE_URL`). Either alone is enough to
    mount; with both, the index answers once it holds an elevation layer.
    `MAPTERHORN_TILES` overrides Mapterhorn's tile URL; empty turns it off,
    and with it the tile routes at `MAPTERHORN_TILES_PREFIX`.
    """
    index = None
    if supports_elevation():
        url = database_url or environ.get("DATABASE_URL")
        if url is None:
            log.warning("The raster index needs DATABASE_URL; elevation reads it not")
        else:
            from macrostrat.raster_index import RasterIndex

            # Synchronous, like the raster layers: rio-tiler's readers are
            # synchronous, so these are sync endpoints run in the threadpool.
            index = RasterIndex(sync_engine(url))
    else:
        log.warning(
            "macrostrat.raster_layers >= 0.4 is not installed; no COG elevation"
        )

    legacy = None
    legacy_url = legacy_url or environ.get("ELEVATION_DATABASE_URL")
    if legacy_url:
        legacy = LegacyElevation(legacy_url)

    if index is None and legacy is None:
        log.warning("No elevation backend is configured; routes not mounted")
        return False

    mapterhorn = None
    mapterhorn_url = environ.get("MAPTERHORN_TILES", MAPTERHORN_TILES)
    if index is not None and mapterhorn_url:
        mapterhorn = MapterhornElevation(mapterhorn_url)

    app.include_router(
        build_elevation_router(index, legacy, mapterhorn=mapterhorn),
        prefix=TOPOGRAPHY_PREFIX,
        tags=["Surfaces"],
    )
    if mapterhorn is not None:
        from ..auth import require_scope
        from ..rasters import NAMED_LAYER_SCOPE
        from .mapterhorn_tiles import mapterhorn_tile_router

        # Behind the layers' scope, so it is not an open proxy to Mapterhorn.
        app.include_router(
            mapterhorn_tile_router(
                mapterhorn, index, GEBCO_LAYER, MAPTERHORN_TILES_PREFIX
            ),
            prefix=MAPTERHORN_TILES_PREFIX,
            tags=["Rasters"],
            dependencies=[Depends(require_scope(NAMED_LAYER_SCOPE))],
        )
    return True
