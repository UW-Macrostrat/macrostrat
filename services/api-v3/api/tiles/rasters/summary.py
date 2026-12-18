"""`/summary`: how many rasters a mosaic holds and where, without their footprints.

A client that needs a count or an extent should not download every footprint:
COP30's `/footprints` GeoJSON is 12 MB.
"""

from typing import Optional

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import text

__all__ = ["add_summary_route"]

_SUMMARY = text(
    """
    WITH selected AS (
      SELECT footprint FROM raster_layers.raster
      WHERE layer = ANY(CAST(:layers AS text[]))
        AND (CAST(:rasters AS text[]) IS NULL OR slug = ANY(CAST(:rasters AS text[])))
    ), extent AS (SELECT count(*) n, ST_Extent(footprint) e FROM selected)
    SELECT n, ST_XMin(e) west, ST_YMin(e) south, ST_XMax(e) east, ST_YMax(e) north
    FROM extent
    """
)


class MosaicSummary(BaseModel):
    rasters: int = Field(description="Rasters selected, after `?datasets=`")
    bounds: Optional[tuple[float, float, float, float]] = Field(
        description="Extent of their footprints; null when there are none"
    )


def add_summary_route(factory, index) -> None:
    """Register `/summary` on a mosaic factory."""

    @factory.router.get(
        "/summary", response_model=MosaicSummary, summary="Raster count and extent"
    )
    def summary(
        src_path=Depends(factory.path_dependency),
        backend_params=Depends(factory.backend_dependency),
    ) -> MosaicSummary:
        """Unlike TileJSON and `/info`, says when nothing is selected."""
        with factory.backend(src_path, **backend_params.as_dict()) as mosaic:
            layers, rasters = list(mosaic.input), mosaic.rasters

        with index.engine.connect() as conn:
            row = conn.execute(_SUMMARY, dict(layers=layers, rasters=rasters)).one()
        bounds = None
        if row.n > 0 and row.west is not None:
            bounds = (row.west, row.south, row.east, row.north)
        return MosaicSummary(rasters=row.n, bounds=bounds)
