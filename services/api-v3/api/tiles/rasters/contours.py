"""`/contours/{z}/{x}/{y}`: contour lines of a layer as a vector tile.

Read through the same mosaic as the image tiles, so the same files, zoom range
(404 outside it) and `?datasets=` apply. Levels are in the layer's own units:
metres for elevation, whatever a subsurface surface is stored in.
"""

import math
from typing import Optional

import contourpy
import mapbox_vector_tile
import numpy as np
from fastapi import Depends, HTTPException, Path, Query, Response
from rio_tiler.errors import EmptyMosaicError, NoAssetFoundError, TileOutsideBounds
from shapely.geometry import LineString, MultiLineString, box
from typing_extensions import Annotated

__all__ = ["add_contour_route", "CONTOUR_LAYER", "default_interval"]

CONTOUR_LAYER = "contours"
MVT_MEDIA_TYPE = "application/vnd.mapbox-vector-tile"

TILE = 512  # as the @2x image tiles
BUFFER = 8  # pixels read past each edge, so lines meet across tiles
EXTENT = 4096
INDEX_EVERY = 5
MAX_LEVELS = 500

# Contours may run a little past the tile, so renderers join them at its edge.
_CLIP = box(-64, -64, EXTENT + 64, EXTENT + 64)


def default_interval(z: int) -> float:
    """Metres between lines at a zoom: legible density for continental relief."""
    if z <= 7:
        return 500
    if z >= 12:
        return 10
    return {8: 200, 9: 100, 10: 50, 11: 20}[z]


def _smooth(data: np.ma.MaskedArray) -> np.ma.MaskedArray:
    """3×3 mean that ignores masked pixels: DEM noise otherwise makes lines jagged."""
    mask = np.ma.getmaskarray(data)
    values = np.pad(data.filled(0.0), 1, mode="edge")
    weights = np.pad((~mask).astype("float64"), 1, mode="edge")
    rows, cols = data.shape
    total = np.zeros(data.shape)
    count = np.zeros(data.shape)
    for dy in range(3):
        for dx in range(3):
            total += values[dy : dy + rows, dx : dx + cols]
            count += weights[dy : dy + rows, dx : dx + cols]
    smoothed = np.divide(total, count, out=np.zeros(data.shape), where=count > 0)
    return np.ma.masked_array(smoothed, mask=mask)


def contour_tile(data: np.ma.MaskedArray, interval: float) -> bytes:
    """Lines of a buffered `TILE + 2·BUFFER` grid, as one MVT layer.

    One feature per level, with `ele` and `index` (every fifth level).
    """
    if data.count() == 0:
        return b""
    low, high = float(data.min()), float(data.max())
    first = math.ceil(low / interval)
    last = math.floor(high / interval)
    if last - first + 1 > MAX_LEVELS:
        raise HTTPException(
            status_code=422,
            detail=f"An interval of {interval} draws over {MAX_LEVELS} lines here",
        )

    generator = contourpy.contour_generator(
        z=_smooth(data), line_type=contourpy.LineType.Separate, corner_mask=True
    )
    scale = EXTENT / TILE
    features = []
    for step in range(first, last + 1):
        level = step * interval
        lines = [
            LineString((line + 0.5 - BUFFER) * scale)
            for line in generator.lines(level)
            if len(line) > 1
        ]
        if not lines:
            continue
        # Levels are separate features, so topology needs no guarding; 15× faster.
        geometry = (
            MultiLineString(lines)
            .intersection(_CLIP)
            .simplify(scale / 2, preserve_topology=False)
        )
        if geometry.is_empty:
            continue
        features.append(
            dict(
                geometry=geometry,
                properties=dict(ele=round(level, 6), index=step % INDEX_EVERY == 0),
            )
        )
    if not features:
        return b""
    return mapbox_vector_tile.encode(
        [dict(name=CONTOUR_LAYER, features=features)],
        default_options=dict(extents=EXTENT, y_coord_down=True),
    )


def add_contour_route(factory, source=None) -> None:
    """Register `/contours/{z}/{x}/{y}` on a mosaic factory, or a single reader's.

    `source` replaces the factory's backend or reader for contours alone.
    """
    # A mosaic answers with its assets too; a reader (Mapterhorn) with the image.
    mosaic = hasattr(factory, "backend")
    if mosaic:
        open_source, source_dependency = factory.backend, factory.backend_dependency
    else:
        open_source, source_dependency = factory.reader, factory.reader_dependency
    open_source = source or open_source

    @factory.router.get(
        "/contours/{z}/{x}/{y}",
        responses={200: {"content": {MVT_MEDIA_TYPE: {}}}},
        response_class=Response,
        summary="Contour lines as a vector tile",
    )
    def contours(
        z: Annotated[int, Path(ge=0)],
        x: Annotated[int, Path(ge=0)],
        y: Annotated[int, Path(ge=0)],
        src_path=Depends(factory.path_dependency),
        source_params=Depends(source_dependency),
        interval: Annotated[
            Optional[float],
            Query(gt=0, description="Between lines, in the layer's units"),
        ] = None,
    ):
        """Layer `contours`: `ele` per line, `index` on every fifth. The interval
        defaults by zoom, in metres (500 at z7 to 10 at z12)."""
        tms = factory.supported_tms.get("WebMercatorQuad")
        if interval is None:
            interval = default_interval(z)
        with open_source(src_path, tms=tms, **source_params.as_dict()) as source:
            try:
                result = source.tile(
                    x,
                    y,
                    z,
                    tilesize=TILE,
                    buffer=BUFFER,
                    indexes=(1,),
                    resampling_method="bilinear",
                    reproject_method="bilinear",
                )
            except (NoAssetFoundError, EmptyMosaicError, TileOutsideBounds):
                result = None
        if result is None:
            image, assets = None, []
        elif mosaic:
            image, assets = result
        else:
            image, assets = result, []

        content = b""
        if image is not None:
            content = contour_tile(image.array[0].astype("float64"), interval)
        return Response(
            content,
            media_type=MVT_MEDIA_TYPE,
            headers={"X-Asset-Count": str(len(assets))},
        )
