"""What a mosaic tile costs to assemble, reported without opening a file.

`…/tiles/{tileMatrixSetId}/{z}/{x}/{y}/info` makes the same selection the tile
does — the mount's own floor, ranking and overscale rule — and adds what the
index knows about each file's scale: whether the tile is past its native
resolution, and whether an overview close to the tile's pixel size exists or the
read has to decimate a much finer level.

The scale arithmetic is in zoom levels from the index's `maxzoom` and the
file's overview factors, not from pixel sizes read off the file.
"""

import math
from typing import Literal, Optional

from fastapi import Depends, Path, Query
from pydantic import BaseModel, Field
from sqlalchemy import text
from typing_extensions import Annotated

from macrostrat.raster_index import resolution_for_zoom

__all__ = ["add_tile_info_route"]

# Rasters the floor kept out: they cover the tile but `z` is too coarse for them.
_BELOW_FLOOR = text(
    """
    SELECT count(*)
    FROM raster_layers.raster r
    JOIN raster_layers.layer l ON r.layer = l.slug
    WHERE r.layer = ANY(CAST(:layers AS text[]))
      AND (CAST(:rasters AS text[]) IS NULL OR r.slug = ANY(CAST(:rasters AS text[])))
      AND ST_Intersects(r.footprint, ST_Transform(ST_TileEnvelope(:z, :x, :y), 4326))
      AND CAST(:z AS integer) < coalesce(r.minzoom, l.minzoom, 0) - CAST(:tolerance AS integer)
    """
)

_OVERVIEWS = text(
    """
    SELECT layer, slug, info -> 'overviews' overviews
    FROM raster_layers.raster
    WHERE layer = ANY(CAST(:layers AS text[])) AND slug = ANY(CAST(:slugs AS text[]))
    """
)

Scale = Literal["overzoomed", "native", "underzoomed", "unknown"]


class TileAsset(BaseModel):
    layer: str
    slug: Optional[str]
    href: str
    minzoom: Optional[int]
    maxzoom: Optional[int]
    floor: Optional[int] = Field(description="Coarsest zoom this raster is read at")
    overviews: Optional[list[int]] = Field(
        description="The file's overview factors, as the index recorded them"
    )
    scale: Scale = Field(
        description=(
            "`overzoomed`: past native resolution, pixels magnified. `native`: full "
            "resolution or an overview within 2× of the tile's pixels. "
            "`underzoomed`: even the coarsest overview is ≥ 2× finer than the tile."
        )
    )
    overview: Optional[int] = Field(
        description="Overview factor the read uses (1 is full resolution)"
    )
    excess: Optional[float] = Field(
        description=(
            "Per axis, how much finer the level read is than the tile's pixels "
            "(below 1 when overzoomed). Pixels read per pixel drawn is its square."
        )
    )
    bounds: Optional[tuple[float, float, float, float]] = None


class TileSelection(BaseModel):
    minzoom: int = Field(description="Advertised in TileJSON; tiles below are 404")
    maxzoom: int = Field(description="Advertised in TileJSON; tiles above are 404")
    rendered: bool = Field(description="Whether the tile route renders this tile")
    zoom_tolerance: int
    scale_aware: bool
    allow_overscaled: bool
    asset_count: int
    below_floor: int = Field(
        description="Rasters covering the tile that the zoom floor left out"
    )


class TileInfo(BaseModel):
    tile: dict
    pixel_size: float = Field(description="Metres per tile pixel at the tile's centre")
    selection: TileSelection
    assets: list[TileAsset]


def _scale(z: int, maxzoom: Optional[int], overviews: Optional[list[int]]):
    """(scale, overview factor read, per-axis excess) in zoom-level arithmetic."""
    if maxzoom is None:
        return "unknown", None, None
    decimation = 2.0 ** (maxzoom - z)
    if decimation <= 1:
        return "overzoomed", 1, round(decimation, 3)
    # GDAL reads the coarsest overview still at least as fine as the request.
    factors = [1] + sorted(f for f in (overviews or []) if f <= decimation)
    factor = factors[-1]
    excess = decimation / factor
    if excess >= 2:
        return "underzoomed", factor, round(excess, 2)
    return "native", factor, round(excess, 2)


def add_tile_info_route(factory, index) -> None:
    """Register `/tiles/{tileMatrixSetId}/{z}/{x}/{y}/info` on a mosaic factory."""
    tms_ids = Literal[tuple(factory.supported_tms.list())]

    @factory.router.get(
        "/tiles/{tileMatrixSetId}/{z}/{x}/{y}/info",
        response_model=TileInfo,
        summary="How a tile is assembled",
    )
    def tile_info(
        tileMatrixSetId: Annotated[tms_ids, Path()],
        z: Annotated[int, Path(ge=0)],
        x: Annotated[int, Path(ge=0)],
        y: Annotated[int, Path(ge=0)],
        src_path=Depends(factory.path_dependency),
        backend_params=Depends(factory.backend_dependency),
        scale: Annotated[int, Query(ge=1, le=4, description="Tile pixel ratio")] = 1,
    ) -> TileInfo:
        """The files a tile reads and the scale each is read at. Opens none of them."""
        tms = factory.supported_tms.get(tileMatrixSetId)
        with factory.backend(src_path, tms=tms, **backend_params.as_dict()) as mosaic:
            mosaic.assets_for_tile(x, y, z)
            assets = list(mosaic.resolved_assets)
            tolerance = mosaic.zoom_tolerance
            options = dict(
                minzoom=mosaic.minzoom,
                maxzoom=mosaic.maxzoom,
                rendered=mosaic.minzoom <= z <= mosaic.maxzoom,
                zoom_tolerance=tolerance,
                scale_aware=mosaic.scale_aware,
                allow_overscaled=mosaic.allow_overscaled,
            )
            layers, rasters = list(mosaic.input), mosaic.rasters

        with index.engine.connect() as conn:
            below = conn.execute(
                _BELOW_FLOOR,
                dict(
                    layers=layers, rasters=rasters, z=z, x=x, y=y, tolerance=tolerance
                ),
            ).scalar()
            rows = conn.execute(
                _OVERVIEWS,
                dict(layers=layers, slugs=[a.slug for a in assets if a.slug]),
            ).all()
        overviews = {(r.layer, r.slug): r.overviews for r in rows}

        west, south, east, north = tms.bounds(x, y, z)
        latitude = (south + north) / 2
        # The tile's own pixels are `scale` times finer than the zoom's.
        effective = z + math.log2(scale)

        reports = []
        for a in assets:
            ovr = overviews.get((a.layer, a.slug))
            kind, factor, excess = _scale(effective, a.maxzoom, ovr)
            floor = None
            if a.minzoom is not None:
                floor = a.minzoom - tolerance
            reports.append(
                TileAsset(
                    layer=a.layer,
                    slug=a.slug,
                    href=a.href,
                    minzoom=a.minzoom,
                    maxzoom=a.maxzoom,
                    floor=floor,
                    overviews=ovr,
                    scale=kind,
                    overview=factor,
                    excess=excess,
                    bounds=a.bounds,
                )
            )

        return TileInfo(
            tile=dict(
                tileMatrixSetId=tileMatrixSetId,
                z=z,
                x=x,
                y=y,
                scale=scale,
                bounds=(west, south, east, north),
            ),
            pixel_size=round(resolution_for_zoom(effective, latitude=latitude), 1),
            selection=TileSelection(
                **options, asset_count=len(assets), below_floor=below
            ),
            assets=reports,
        )
