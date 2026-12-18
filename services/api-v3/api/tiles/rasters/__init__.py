"""Raster mosaic layers, served from the `raster_layers` index.

Macrostrat's raster layers are declared here the way vector layers are declared
in the tileserver's `__init__`: as data. Everything else — asset selection,
compositing, rendering — belongs to `macrostrat.raster_index` /
`macrostrat.raster_layers`, which are deliberately kept at arm's length from the
rest of the tile server so raster work can be tested on its own.

Registration is optional: where the raster libraries aren't installed, the tile
server starts without these routes.

Two things are Macrostrat-specific and live here rather than in the libraries:
the `?classes=` shorthand on categorical layers (see `_class_filter_dependency`),
and a WMTS service advertising one layer per class, so GIS clients can pick a
mineral from a list instead of hand-editing a URL (see `_class_renders`).
"""

from dataclasses import dataclass
from os import environ
from typing import Callable, Optional

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Path, Query
from fastapi.routing import APIRoute
from typing_extensions import Annotated

from macrostrat.utils import get_logger

from ..auth import require_layer_scope, require_scope
from ..sync_engine import sync_engine

log = get_logger(__name__)

__all__ = ["register_raster_routes", "RASTER_LAYERS", "RASTER_PREFIX"]

# Where raster layers are mounted. The factory has to be *told* its prefix as
# well as mounted at it — see `_layer_router`.
RASTER_PREFIX = "/rasters"

# Any indexed layer, by name, rendered from its row in the index unless a
# configured layer of the same slug overrides it.
NAMED_LAYER_PREFIX = RASTER_PREFIX + "/layer/{layer}"
# The website's own tile scope (`map_tiles.SCOPE`), so its one token covers these;
# a delegated token scoped `rasters:<layer>` reads that layer alone.
NAMED_LAYER_SCOPE = "tiles:map"

# Layers whose tiles are 404s where every raster is past its native zoom, so the
# map magnifies the parent it holds. Continuous data only: magnifying blends
# a categorical layer's classes. Coastal tiles still read the overscaled sea.
MAGNIFIED_BY_CLIENT = {"global-topography"}

# One indexed raster by id, in a layer or not: how a raster waiting in the inbox
# is looked at before it is placed. `raster` is likewise not a configured slug.
SINGLE_RASTER_PREFIX = RASTER_PREFIX + "/raster/{raster_id}"


class _AssetCountRoute(APIRoute):
    """Replaces titiler's `X-Assets` file list with `X-Asset-Count`.

    The count is what a tile cost to assemble; the list is at `…/assets`.
    """

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request):
            response = await handler(request)
            assets = response.headers.get("x-assets")
            if assets is not None:
                del response.headers["x-assets"]
                response.headers["X-Asset-Count"] = str(len(assets.split(",")))
            return response

        return route


def _asset_count_router() -> APIRouter:
    return APIRouter(route_class=_AssetCountRoute)


def _limit_to_advertised_zooms(factory, index, magnified_by_client=False):
    """Render tiles only within the zoom range TileJSON and WMTS advertise.

    Below it a multi-file layer opens ~4× the files per level (COP30: 120 at
    z5, which fails); a 404 says so instead of an expensive or empty tile.

    Returns a backend that magnifies server-side, for contours: a vector
    tile that 404s is drawn empty rather than magnified.
    """
    from functools import partial

    from macrostrat.raster_layers.backend import PGRasterMosaic

    class ZoomLimitedMosaic(PGRasterMosaic):
        def tile(self, x, y, z, *args, **kwargs):
            if not self.minzoom <= z <= self.maxzoom:
                raise HTTPException(
                    status_code=404,
                    detail=(
                        f"Zoom {z} is outside this layer's tiles "
                        f"(z{self.minzoom}–{self.maxzoom}, as its TileJSON says)"
                    ),
                )
            return super().tile(x, y, z, *args, **kwargs)

    class NativeTileMosaic(ZoomLimitedMosaic):
        def assets_for_tile(self, x, y, z, **kwargs):
            hrefs = super().assets_for_tile(x, y, z, **kwargs)
            assets = self.resolved_assets
            if assets and all(asset.overscaled for asset in assets):
                raise HTTPException(
                    status_code=404,
                    detail="Every raster here is past its own resolution",
                )
            return hrefs

    backend = ZoomLimitedMosaic
    if magnified_by_client:
        backend = NativeTileMosaic
    options = dict(index=index, **factory.backend_options)
    # titiler looks `backend` up per request, so replacing it here takes effect.
    factory.backend = partial(backend, **options)
    return partial(ZoomLimitedMosaic, **options)


def raster_layer_configs():
    """Layers whose handling overrides the by-name defaults.

    Each is served at the by-name address of its slug, so a layer needs one
    only to change how it is read or drawn — resampling, compositing several
    index layers, backend options — never to be served at all.
    """
    from macrostrat.raster_layers import RasterLayerConfig

    from ..elevation import ELEVATION_LAYERS, ZOOM_TOLERANCE

    # Continuous 1° products; their tiles stop at the advertised minzoom (8).
    one_degree = dict(resampling="bilinear", class_filtering=False)
    return [
        RasterLayerConfig(slug="cop30", title="Copernicus GLO-30", **one_degree),
        RasterLayerConfig(slug="srtm-gl1", title="SRTM GL1", **one_degree),
        # The surface routes' layers as one picture. Native reads only: the
        # composite advertises GEBCO's z0, where COP30 would open thousands of files.
        RasterLayerConfig(
            slug="global-topography",
            layers=ELEVATION_LAYERS,
            title="Global topography",
            backend_options=dict(zoom_tolerance=ZOOM_TOLERANCE),
            **one_degree,
        ),
    ]


# Kept as a module-level name for discoverability; built lazily because the
# config type comes from an optional dependency.
RASTER_LAYERS = raster_layer_configs


def _class_filter_dependency():
    """Macrostrat's `?classes=` shorthand for the class-filtering algorithm.

    The generic form is `?algorithm=classes&algorithm_params={"classes":[...]}` —
    portable, self-describing, and awkward to type. Since Macrostrat's raster
    layers are overwhelmingly categorical, this tile server accepts the flat form
    too, which is what makes a hand-configured map style readable. Both appear in
    the OpenAPI spec, and the generic form still wins if somebody sends both.

    This lives here rather than in `macrostrat.raster_layers` because it is a
    convenience of *this* application: a client pointed at some other tile server
    would find `?classes=` silently ignored, whereas the generic form either
    works or fails loudly.

    Built as a closure so the optional raster libraries are imported when routes
    are constructed, not when this module is imported.
    """
    from macrostrat.raster_layers import ClassFilter, categorical_algorithms

    # `Algorithms.dependency` builds a fresh function per access, so it has to be
    # captured once — otherwise FastAPI sees a new dependency on every call.
    standard_algorithms = categorical_algorithms().dependency

    def class_filter_params(
        classes: Annotated[
            Optional[str],
            Query(
                description=(
                    "Comma-separated classes to show, by name — e.g. "
                    "`classes=Alunite,Muscovite`. Everything else in the tile is "
                    "masked. Shorthand for `algorithm=classes`; names come from "
                    "the layer's vocabulary (`GET /rasters/{layer}/layer`), and "
                    "an unknown one is a 400."
                ),
            ),
        ] = None,
        algorithm=Depends(standard_algorithms),
    ):
        # An explicit `?algorithm=` is the more specific request, so it wins.
        if algorithm is not None or not classes:
            return algorithm

        names = [name.strip() for name in classes.split(",") if name.strip()]
        if not names:
            return None
        return ClassFilter(classes=names)

    return class_filter_params


def _supported_tms():
    """The tile grids these layers serve: WebMercatorQuad, and only that.

    Not a cosmetic restriction. Asset selection computes a tile's extent with
    `ST_TileEnvelope`, which is Web Mercator by definition, so a request in any
    other grid would select assets for the wrong patch of ground. titiler
    advertises every grid morecantile knows by default, so this closes a latent
    bug as well as keeping the WMTS document to a sane size — the default list
    produced 746 KB of Capabilities for *four* layers.
    """
    import morecantile
    from morecantile.defaults import TileMatrixSets

    return TileMatrixSets({"WebMercatorQuad": morecantile.tms.get("WebMercatorQuad")})


def _class_renders(index):
    """One WMTS layer per class, so GIS clients can pick a mineral from a list.

    WMTS has no way to filter a layer by pixel value — no OGC standard does — and
    the standardized equivalent is to advertise each class as its own layer.
    That turns "show me only Alunite" from a URL a user has to hand-edit into an
    entry in QGIS's Add WMTS dialog, which is the whole point of serving WMTS at
    all.

    Resolved per Capabilities request rather than at startup, so classes added to
    the layer later show up without a restart. The slugs are the backend's input,
    so a by-name layer advertises the vocabulary of whichever layer the path names.
    """

    def get_renders(src_dst):
        for slug in src_dst.input:
            categories = index.get_categories(slug)
            if categories:
                return {c.label: {"classes": c.label} for c in categories}
        return {}

    return get_renders


def _layer_router(config, index, prefix: str):
    """One layer's routes: the mosaic, the `?classes=` shorthand, and WMTS.

    `RasterLayerConfig.router` would build most of this, but both the shorthand
    and the WMTS extension need to reach the factory, so it is constructed here.

    `prefix` is passed rather than derived so that the value the factory is told
    and the value it is mounted at come from one place. Mounting a router does
    not tell it where it lives, and titiler builds absolute URLs from
    `router_prefix`: leaving it empty makes every URL the layer advertises —
    TileJSON `tiles`, and the WMTS `ResourceURL` templates — point at
    `/tiles/...` instead of `/rasters/layer/<slug>/tiles/...`, which 404s. Nothing in
    Macrostrat's own web client noticed, because it builds tile URLs itself.
    """
    from titiler.mosaic.extensions.wmts import wmtsExtension

    from macrostrat.raster_layers import RasterMosaicFactory, fixed_layers

    from .contours import add_contour_route
    from .summary import add_summary_route
    from .tile_info import add_tile_info_route

    overrides = {}
    if config.class_filtering:
        # Our dependency covers both `?classes=` and the generic `?algorithm=`,
        # so the library's own registration must not overwrite it.
        overrides["class_filtering"] = False
        overrides["process_dependency"] = _class_filter_dependency()

    factory = RasterMosaicFactory(
        index=index,
        path_dependency=fixed_layers(*config.layer_slugs),
        dataset_dependency=_dataset_params(config.resampling),
        default_colormap=config.colormap,
        use_index_colormap=config.use_index_colormap,
        backend_options=config.backend_options,
        optional_headers=config.optional_headers,
        router=_asset_count_router(),
        router_prefix=prefix,
        supported_tms=_supported_tms(),
        extensions=[wmtsExtension(get_renders=_class_renders(index))],
        **overrides,
    )
    magnifying = _limit_to_advertised_zooms(
        factory, index, config.slug in MAGNIFIED_BY_CLIENT
    )
    add_tile_info_route(factory, index)
    add_summary_route(factory, index)
    add_contour_route(factory, source=magnifying)
    return factory.router


def _named_layer(
    layer: Annotated[str, Path(description="Slug of a layer in the raster index")],
) -> list[str]:
    return [layer]


def _named_layer_router(index, prefix: str):
    """The mosaic routes for whichever layer the path names.

    Rendered from the layer's row alone — its colormap and class vocabulary —
    with none of the per-layer curation a configured mount carries. `nearest`
    because it is the only resampling that is safe without knowing whether the
    layer is categorical; `?resampling=` overrides it.
    """
    from titiler.core.resources.enums import OptionalHeader
    from titiler.mosaic.extensions.wmts import wmtsExtension

    from macrostrat.raster_layers import RasterMosaicFactory

    from .contours import add_contour_route
    from .dataset import add_dataset_route
    from .summary import add_summary_route
    from .tile_info import add_tile_info_route

    factory = RasterMosaicFactory(
        index=index,
        path_dependency=_named_layer,
        dataset_dependency=_dataset_params("nearest"),
        # Becomes `X-Asset-Count`: see `_AssetCountRoute`.
        optional_headers=[OptionalHeader.x_assets],
        router=_asset_count_router(),
        router_prefix=prefix,
        supported_tms=_supported_tms(),
        class_filtering=False,
        process_dependency=_class_filter_dependency(),
        extensions=[wmtsExtension(get_renders=_class_renders(index))],
    )
    _limit_to_advertised_zooms(factory, index)
    add_tile_info_route(factory, index)
    add_summary_route(factory, index)
    add_dataset_route(factory, index)
    add_contour_route(factory)
    return factory.router


def _href_lookup(index) -> Callable[[int], Optional[str]]:
    """Where a raster lives, by its id in the index."""
    from sqlalchemy import text

    sql = text("SELECT href FROM raster_layers.raster WHERE id = :id")

    def lookup(raster_id: int) -> Optional[str]:
        with index.engine.connect() as conn:
            return conn.execute(sql, dict(id=raster_id)).scalar()

    return lookup


def _single_raster_router(lookup: Callable[[int], Optional[str]], prefix: str):
    """One raster's own routes, read straight from the file.

    No layer is involved, so none of a layer's rendering applies: the picture
    is the file's own colormap if it has one, else `?rescale=` and
    `?colormap_name=`. The id is resolved here, so only an indexed raster can
    be read — never an address the caller supplies.
    """
    from titiler.core.factory import TilerFactory

    def raster_href(
        raster_id: Annotated[int, Path(description="Id of a raster in the index")],
    ) -> str:
        href = lookup(raster_id)
        if href is None:
            raise HTTPException(status_code=404, detail=f"No raster {raster_id}")
        return href

    factory = TilerFactory(
        path_dependency=raster_href,
        dataset_dependency=_dataset_params("nearest"),
        router_prefix=prefix,
        supported_tms=_supported_tms(),
        # Tiles, TileJSON, info, statistics and point are what a preview needs.
        add_preview=False,
        add_part=False,
        add_viewer=False,
    )
    return factory.router


def _dataset_params(resampling: str):
    """titiler's dataset parameters with this layer's resampling default.

    Categorical rasters must stay `nearest` — interpolating between class indices
    invents minerals — while `?resampling=` still overrides it.
    """
    from rio_tiler.types import RIOResampling
    from titiler.core.dependencies import DatasetParams

    @dataclass
    class LayerDatasetParams(DatasetParams):
        resampling_method: Annotated[
            RIOResampling,
            Query(
                alias="resampling",
                description=f"RasterIO resampling algorithm. Defaults to `{resampling}`.",
            ),
        ] = resampling

    return LayerDatasetParams


def register_raster_routes(app: FastAPI, database_url: Optional[str] = None) -> bool:
    """Mount raster layers under `/rasters`. Returns whether they were mounted."""
    try:
        from macrostrat.raster_index import RasterIndex
        from macrostrat.raster_layers import (
            install_exception_handlers,
            install_tile_scale_suffix,
        )
    except ImportError as err:
        log.warning("Raster layers are not available: %s", err)
        return False

    url = database_url or environ.get("DATABASE_URL")
    if url is None:
        log.warning("Raster layers need DATABASE_URL; skipping")
        return False

    # A synchronous index alongside the app's asyncpg pool: rio-tiler's readers
    # are synchronous, so these routes are sync `def` endpoints run in
    # Starlette's threadpool, where a sync engine is the right tool.
    index = RasterIndex(sync_engine(url))
    configs = raster_layer_configs()

    # Mounted per layer rather than through `register_raster_layers`, so the
    # `?classes=` shorthand can be wired in. The rest of what that function does
    # is needed either way: without the exception handlers a tile past the edge
    # of coverage is a 5xx, and without the suffix middleware every `@2x` URL is
    # a 422 under titiler 2. The middleware is app-wide, so `/cog` keeps `@2x` too.
    install_exception_handlers(app)
    install_tile_scale_suffix(app)

    # Overrides first: Starlette takes the first matching route, so these win
    # over the generic `{layer}` router below for their own slugs.
    for config in configs:
        prefix = NAMED_LAYER_PREFIX.format(layer=config.slug)
        app.include_router(
            _layer_router(config, index, prefix),
            prefix=prefix,
            tags=["Rasters"],
            # Router-wide, so `/point` and `/footprints` are guarded too, not
            # just the picture. The same scopes the generic router accepts.
            dependencies=[
                Depends(require_scope(NAMED_LAYER_SCOPE, f"rasters:{config.slug}"))
            ],
        )

    app.include_router(
        _named_layer_router(index, NAMED_LAYER_PREFIX),
        prefix=NAMED_LAYER_PREFIX,
        tags=["Rasters"],
        dependencies=[Depends(require_layer_scope(NAMED_LAYER_SCOPE))],
    )

    app.include_router(
        _single_raster_router(_href_lookup(index), SINGLE_RASTER_PREFIX),
        prefix=SINGLE_RASTER_PREFIX,
        tags=["Rasters"],
        dependencies=[Depends(require_scope(NAMED_LAYER_SCOPE))],
    )

    return True
