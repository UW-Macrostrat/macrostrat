"""`/dataset`: the dataset a layer belongs to, and that dataset's layers in order.

A dataset groups layers from one source, such as a geologic model's surfaces
(`schema/raster-datasets`). This is what a client pages through.
"""

from typing import Optional

from fastapi import Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import ProgrammingError

__all__ = ["add_dataset_route"]

# A range is stored on the layer or on its rasters; one raster stands for a mosaic.
_RANGE = """
  coalesce(l.rescale_range, (
    SELECT r.rescale_range FROM raster_layers.raster r
    WHERE r.layer = l.slug ORDER BY r.slug LIMIT 1
  )) AS rescale_range
"""

_LAYER = text(
    f"SELECT l.slug, l.name, {_RANGE} FROM raster_layers.layer l WHERE l.slug = :layer"
)

_DATASET = text(
    """
    SELECT d.slug, d.name, d.description, d.release, d.url, d.license,
      r.author, r.pub_year, r.ref, r.doi, r.url ref_url
    FROM raster_layers.dataset_layer m
    JOIN raster_layers.dataset d ON d.slug = m.dataset
    LEFT JOIN macrostrat.refs r ON r.id = d.ref_id
    WHERE m.layer = :layer
    """
)

_MEMBERS = text(
    f"""
    SELECT l.slug, l.name, {_RANGE}
    FROM raster_layers.dataset_layer m
    JOIN raster_layers.layer l ON l.slug = m.layer
    WHERE m.dataset = :dataset
    ORDER BY m.position NULLS LAST, l.slug
    """
)

# Undefined table and column: the `raster-datasets` chunk isn't applied here.
_NOT_APPLIED = {"42P01", "42703"}


class DatasetLayer(BaseModel):
    slug: str
    name: Optional[str]
    rescale_range: Optional[list[float]] = Field(
        description="Values a continuous layer is drawn between, if recorded"
    )


class Reference(BaseModel):
    author: str
    pub_year: int
    ref: str
    doi: Optional[str]
    url: Optional[str]


class RasterDataset(BaseModel):
    slug: str
    name: str
    description: Optional[str]
    release: Optional[str]
    url: Optional[str]
    license: Optional[str]
    reference: Optional[Reference]
    layers: list[DatasetLayer] = Field(description="In the dataset's own order")


class LayerDataset(BaseModel):
    layer: Optional[DatasetLayer] = Field(
        description="Null for a composite, which has no row of its own"
    )
    dataset: Optional[RasterDataset]


def _layer(row) -> DatasetLayer:
    return DatasetLayer(
        slug=row.slug, name=row.name, rescale_range=_floats(row.rescale_range)
    )


def _floats(values) -> Optional[list[float]]:
    if values is None:
        return None
    return [float(v) for v in values]


def _reference(row) -> Optional[Reference]:
    if row.author is None:
        return None
    return Reference(
        author=row.author,
        pub_year=row.pub_year,
        ref=row.ref,
        doi=row.doi,
        url=row.ref_url,
    )


def _dataset(conn, layer: str) -> Optional[RasterDataset]:
    row = conn.execute(_DATASET, dict(layer=layer)).one_or_none()
    if row is None:
        return None
    members = conn.execute(_MEMBERS, dict(dataset=row.slug)).all()
    return RasterDataset(
        slug=row.slug,
        name=row.name,
        description=row.description,
        release=row.release,
        url=row.url,
        license=row.license,
        reference=_reference(row),
        layers=[_layer(m) for m in members],
    )


def layer_dataset(engine, layer: str) -> LayerDataset:
    with engine.connect() as conn:
        row = conn.execute(_LAYER, dict(layer=layer)).one_or_none()
        this = None
        if row is not None:
            this = _layer(row)
        try:
            dataset = _dataset(conn, layer)
        except ProgrammingError as err:
            if getattr(err.orig, "sqlstate", None) not in _NOT_APPLIED:
                raise
            dataset = None
    return LayerDataset(layer=this, dataset=dataset)


def add_dataset_route(factory, index) -> None:
    """Register `/dataset` on the by-name mosaic factory."""

    @factory.router.get(
        "/dataset", response_model=LayerDataset, summary="The layer's dataset"
    )
    def dataset(src_path=Depends(factory.path_dependency)) -> LayerDataset:
        """The layers that share this one's source, in order, itself included."""
        return layer_dataset(index.engine, src_path[0])
