"""Plate rotations in API v3 (`/api/v3/rotate`), against `rotate.macrostrat.org`.

`macrostrat check -s rotate` covers the `rotate` host itself; these cover API v3's
routes, and compare their answers with the service they replace.
"""

from pytest import approx, fixture, mark, skip
from requests import RequestException, Session

client = Session()

REFERENCE = "https://rotate.macrostrat.org/api"
MADISON = "-89.4,43.07"

# The models Rockd, PBDB and the website request, and Madison's position at 100 Ma
MODELS = {
    "Scotese": [-50.277, 38.316],
    "Wright2013": [-43.851, 47.340],
    "Seton2012": [-48.936, 40.287],
}

# One point per continent, the South Pole region and mid-Pacific seafloor
POINTS = [
    MADISON,
    "-60,-15",
    "20,5",
    "100,60",
    "78,20",
    "135,-25",
    "0,-89",
    "-150,10",
]


@fixture(scope="module")
def rotate(base_url):
    def get(path, **params):
        return client.get(f"{base_url}/api/v3/rotate{path}", params=params, timeout=30)

    return get


@fixture(scope="module")
def reference():
    """The live service on birdnest; skips once it can't be reached."""

    def get(path, **params):
        try:
            res = client.get(REFERENCE + path, params=params, timeout=30)
        except RequestException as err:
            skip(f"{REFERENCE} is unreachable: {err}")
        assert res.status_code == 200, res.url
        return res.json()

    return get


def ok(res):
    assert res.status_code == 200, f"{res.url}: {res.text[:300]}"
    return res.json()


def test_models(rotate):
    models = {m["name"]: m for m in ok(rotate("/model"))}
    assert set(MODELS) <= set(models)
    for model in models.values():
        assert set(model) == {"id", "name", "min_age", "max_age"}
    assert models["Scotese"]["max_age"] == 550


@mark.parametrize("model", MODELS)
def test_reconstruct(rotate, model):
    """Rockd's request."""
    res = rotate(
        "/reconstruct", lng=-89.4, lat=43.07, age=100, model=model, referrer="rockd"
    )
    body = ok(res)
    assert body["type"] == "FeatureCollection"
    [feature] = body["features"]
    assert feature["geometry"]["coordinates"] == approx(MODELS[model], abs=0.01)


def test_reconstruct_present_day(rotate):
    body = ok(rotate("/reconstruct", lng=-89.4, lat=43.07, age=0, model="Scotese"))
    assert body["features"][0]["geometry"]["coordinates"] == [-89.4, 43.07]


@mark.parametrize("params", [{"age": 9999}, {"model": "Unknown"}])
def test_reconstruct_is_null_on_no_plate(rotate, params):
    params = {"lng": -89.4, "lat": 43.07, "age": 100, "model": "Scotese", **params}
    assert ok(rotate("/reconstruct", **params)) is None


def test_points(rotate):
    """PBDB's request: a batch of points, whose plate IDs it stores."""
    data = f"{MADISON} 0,-89"
    res = ok(rotate("/point", model="Scotese", time=100, include_failures=1, data=data))
    assert [f["properties"]["plate_id"] for f in res] == [101, 802]
    assert res[0]["geometry"]["coordinates"] == approx(MODELS["Scotese"], abs=0.01)


def test_point_failures(rotate):
    """Failures keep their place in a batch only when asked for."""
    params = dict(model="Scotese", time=9999, data=MADISON)
    assert ok(rotate("/point", **params)) == []
    assert ok(rotate("/point", **params, include_failures=1)) == [None]


def test_rotate_one_plate(rotate):
    params = dict(time=100, model="Seton2012", plate_id=101)
    axis_angle = ok(rotate("/rotate", **params))
    assert set(axis_angle) == {"axis", "angle", "plate_id"}
    quaternion = ok(rotate("/rotate", **params, quaternion="true"))
    assert set(quaternion) == {"quaternion", "plate_id"}
    assert quaternion["quaternion"] == approx(
        [0.95713, -0.00563, 0.08270, 0.27753], abs=1e-4
    )


@mark.parametrize(
    "path, params",
    [
        ("/rotate", dict(time=100, model="Unknown")),
        ("/rotate", dict(time=100, model="Seton2012", plate_id=99999)),
    ],
)
def test_unknown_rotation(rotate, path, params):
    assert rotate(path, **params).status_code == 404


def test_rotate_series(rotate):
    res = ok(
        rotate(
            "/rotate-series", model="Seton2012", time_start=3, time_end=1, interval=1
        )
    )
    assert [step["time"] for step in res] == [3, 2]
    assert all(step["rotations"] for step in res)


def test_plates(rotate):
    plates = ok(rotate("/plates", model="Seton2012"))
    assert {"type", "geometry", "properties"} <= set(plates[0])
    assert "plate_id" in plates[0]["properties"]
    assert ok(rotate("/plates", model="Unknown")) is None


@mark.parametrize("dataset", ["ne_110m_land", "macrostrat_columns"])
def test_feature_dataset(rotate, dataset):
    """The website's paleogeography pages draw both."""
    assert dataset in ok(rotate("/feature"))
    features = ok(rotate(f"/feature/{dataset}", model="Wright2013"))
    assert "plate_id" in features[0]["properties"]


def test_readable_from_any_origin(rotate, base_url):
    res = client.get(
        f"{base_url}/api/v3/rotate/model", headers={"Origin": "https://example.org"}
    )
    assert res.headers.get("access-control-allow-origin") == "*"


## Agreement with the service being replaced


@mark.parametrize("age", [5, 66, 150, 400])
@mark.parametrize("model", [*MODELS, "PalaeoPlates"])
def test_points_match_reference(rotate, reference, model, age):
    params = dict(model=model, time=age, include_failures=1, data=" ".join(POINTS))
    expected = reference("/point", **params)
    result = ok(rotate("/point", **params))
    assert len(result) == len(expected) == len(POINTS)
    for point, new, old in zip(POINTS, result, expected):
        assert (new is None) == (old is None), point
        if old is None:
            continue
        assert new["properties"] == old["properties"], point
        assert new["geometry"]["coordinates"] == approx(
            old["geometry"]["coordinates"], abs=1e-6
        ), point


@mark.parametrize("age", [2.5, 100])
@mark.parametrize("model", MODELS)
def test_rotations_match_reference(rotate, reference, model, age):
    params = dict(model=model, time=age, quaternion="true")
    expected, result = (
        {r["plate_id"]: r["quaternion"] for r in rotations}
        for rotations in (
            reference("/rotate", **params),
            ok(rotate("/rotate", **params)),
        )
    )
    assert set(result) == set(expected)
    for plate_id, quaternion in expected.items():
        assert result[plate_id] == approx(quaternion, abs=1e-6), plate_id
