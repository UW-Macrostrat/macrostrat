"""
`/rotate`: plate rotations, computed by `corelle.engine`.

These are `rotate.macrostrat.org/api`'s routes with the same response shapes, which
shipped Rockd builds and PBDB's paleocoordinate updater depend on.
"""

from typing import Annotated, Iterator

import numpy as np
from corelle.engine.query import get_sql
from corelle.engine.rotate import (
    RotationError,
    get_all_rotations,
    get_rotation,
    get_rotation_series,
    rotate_point,
    rotate_point_with_plate,
)
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, text

from api.database import DatabaseDep

router = APIRouter(prefix="/rotate", tags=["Plate rotation"])

# Bounds the work of one series request
MAX_SERIES_STEPS = 1000


def get_connection(database: DatabaseDep) -> Iterator[Connection]:
    with database.sync_engine.connect() as conn:
        yield conn


ConnectionDep = Annotated[Connection, Depends(get_connection)]
Model = Annotated[str, Query(description="Rotation model name, as in `/rotate/model`")]
Age = Annotated[float, Query(description="Age in millions of years")]


def _rotation(q, plate_id: int, quaternion: bool) -> dict:
    if quaternion:
        return dict(quaternion=[q.w, q.x, q.y, q.z], plate_id=plate_id)
    return dict(axis=list(q.vec), angle=q.angle(), plate_id=plate_id)


def _point(coordinates) -> dict:
    return dict(type="Point", coordinates=list(coordinates))


def _parse_points(data: str) -> list[list[float]]:
    try:
        points = [[float(v) for v in pair.split(",")] for pair in data.split()]
    except ValueError:
        points = None
    if points is None or any(len(p) != 2 for p in points):
        raise HTTPException(422, "data must be space-separated lon,lat pairs")
    return points


@router.get("/model")
def list_models(conn: ConnectionDep):
    """Rotation models, with the ages each covers"""
    q = text(
        """
        SELECT id, name, min_age::float AS min_age, max_age::float AS max_age
        FROM corelle.model
        ORDER BY id
        """
    )
    return [dict(row) for row in conn.execute(q).mappings()]


@router.get("/reconstruct")
def reconstruct(
    conn: ConnectionDep,
    lng: float,
    lat: float,
    age: Age,
    model: Model,
):
    """A point's position at an age, or `null` if it is on no plate. Used by Rockd."""
    coordinates = rotate_point(conn, [lng, lat], model, age)
    if coordinates is None:
        return None
    return dict(
        type="FeatureCollection",
        features=[dict(type="Feature", geometry=_point(coordinates))],
    )


@router.get("/point")
def rotate_points(
    conn: ConnectionDep,
    data: Annotated[str, Query(description="Space-separated `lon,lat` pairs")],
    time: Age,
    model: Model,
    include_failures: bool = False,
):
    """Positions and plate IDs of several points at an age. Used by PBDB.

    Points on no plate are omitted, or `null` with `include_failures`.
    """
    features = []
    for point in _parse_points(data):
        res = rotate_point_with_plate(conn, point, model, time)
        if res is not None:
            coordinates, plate_id = res
            features.append(
                dict(
                    type="Feature",
                    geometry=_point(coordinates),
                    properties=dict(plate_id=plate_id),
                )
            )
        elif include_failures:
            features.append(None)
    return features


@router.get("/rotate")
def rotate_plates(
    conn: ConnectionDep,
    time: Age,
    model: Model,
    plate_id: int | None = None,
    quaternion: bool = False,
):
    """Rotations of every active plate at an age, or of one plate"""
    try:
        if not plate_id:
            return [
                _rotation(q, id, quaternion)
                for id, q in get_all_rotations(conn, model, time)
            ]
        q = get_rotation(conn, model, plate_id, time)
    except RotationError:
        raise HTTPException(404, f"No rotation model named {model}")
    if q is None:
        raise HTTPException(404, f"{model} has no rotation for plate {plate_id}")
    return _rotation(q, plate_id, quaternion)


@router.get("/rotate-series")
def rotate_plates_series(
    conn: ConnectionDep,
    time_start: Age,
    time_end: Age,
    interval: Annotated[float, Query(gt=0)],
    model: Model,
    quaternion: bool = False,
):
    """Rotations of every active plate from `time_start` down to, not at, `time_end`"""
    if not 0 < (time_start - time_end) / interval <= MAX_SERIES_STEPS:
        raise HTTPException(
            422,
            "time_start must be older than time_end, "
            f"by at most {MAX_SERIES_STEPS} intervals",
        )
    times = np.arange(time_start, time_end, -interval)
    try:
        return [
            dict(
                rotations=[
                    _rotation(q, plate_id, quaternion)
                    for plate_id, q in step["rotations"]
                ],
                time=step["time"],
            )
            for step in get_rotation_series(conn, model, *times)
        ]
    except RotationError:
        raise HTTPException(404, f"No rotation model named {model}")


# Cached GeoJSON runs to megabytes; JSONResponse skips FastAPI's re-encoding.


@router.get("/plates")
def plate_polygons(conn: ConnectionDep, model: Model):
    """A model's plates, as GeoJSON features at their present positions"""
    q = get_sql("modern-plate-polygons-cached")
    return JSONResponse(conn.execute(q, dict(model_name=model)).scalar())


@router.get("/feature")
def list_feature_datasets(conn: ConnectionDep):
    """Feature datasets that have been split by plate"""
    q = text("SELECT DISTINCT dataset_id FROM corelle.feature_cache ORDER BY 1")
    return list(conn.execute(q).scalars())


@router.get("/feature/{dataset}")
def feature_dataset(conn: ConnectionDep, dataset: str, model: Model):
    """A dataset's features split by a model's plates, at their present positions"""
    q = get_sql("feature-dataset-cached")
    params = dict(model_name=model, dataset=dataset)
    return JSONResponse(conn.execute(q, params).scalar())
