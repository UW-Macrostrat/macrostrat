"""Plate rotation service (Corelle), at `rotate_url`.

Each check mirrors a calling pattern seen in production logs. Expected coordinates are
production's answers for Madison, WI at 100 Ma.
"""

from ..model import Check, Contains, JSONPath, Near, Status

MADISON = "-89.4,43.07"

#: Model each client names → Madison's position at 100 Ma.
POINT_MODELS = {
    "Scotese": [-50.277, 38.316],
    "Wright2013": [-43.851, 47.340],
    "Seton2012": [-48.936, 40.287],
}

CHECKS = [
    Check("rotate-frontend", "rotate", "/", [Status(200), Contains("<script")]),
    Check(
        "rotate-models",
        "rotate",
        "/api/model",
        [Status(200), *(Contains(f'"{name}"') for name in POINT_MODELS)],
    ),
    # Rockd hard-codes this route and parameter set in shipped apps.
    Check(
        "rotate-reconstruct-rockd",
        "rotate",
        "/api/reconstruct?lng=-89.4&lat=43.07&age=100&model=Scotese&referrer=rockd",
        [
            Status(200),
            JSONPath("type", equals="FeatureCollection"),
            Near("features[0].geometry.coordinates", POINT_MODELS["Scotese"]),
        ],
    ),
    # PBDB's paleocoordinate updater: one request per model, failures included.
    *(
        Check(
            f"rotate-point-{model.lower()}",
            "rotate",
            f"/api/point?model={model}&time=100&include_failures=1&data={MADISON}",
            [
                Status(200),
                JSONPath("[0].properties.plate_id", equals=101),
                Near("[0].geometry.coordinates", coords),
            ],
        )
        for model, coords in POINT_MODELS.items()
    ),
    # The updater batches points, space-separated.
    Check(
        "rotate-point-batch",
        "rotate",
        f"/api/point?model=Scotese&time=100&include_failures=1&data={MADISON}+0,-89",
        [
            Status(200),
            JSONPath("[0].properties.plate_id", equals=101),
            JSONPath("[1].properties.plate_id", equals=802),
        ],
    ),
    # Web paleogeography pages.
    Check(
        "rotate-quaternions",
        "rotate",
        "/api/rotate?time=100&model=Seton2012&quaternion=true",
        [Status(200), JSONPath("[0].quaternion")],
    ),
    Check(
        "rotate-plates",
        "rotate",
        "/api/plates?model=Seton2012",
        [Status(200), JSONPath("[0].properties.plate_id")],
    ),
    *(
        Check(
            f"rotate-feature-{dataset}",
            "rotate",
            f"/api/feature/{dataset}?model=Wright2013",
            [Status(200), JSONPath("[0].properties.plate_id")],
        )
        for dataset in ("ne_110m_land", "macrostrat_columns")
    ),
]
