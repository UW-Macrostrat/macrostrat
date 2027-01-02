"""The reference pages load a pinned Scalar and a spec relative to their own address."""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.docs import SCALAR_INTEGRITY, SCALAR_URL, router
from api.forwarded_prefix import ForwardedPrefix

app = FastAPI(docs_url=None, redoc_url=None)
app.include_router(router)
app.add_middleware(ForwardedPrefix)
client = TestClient(app)


def test_docs_pin_scalar():
    res = client.get("/docs")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/html")
    assert f'src="{SCALAR_URL}" integrity="{SCALAR_INTEGRITY}"' in res.text
    assert "@latest" not in SCALAR_URL


def test_docs_spec_is_relative():
    for headers in ({}, {"X-Forwarded-Prefix": "/api/v3"}):
        res = client.get("/docs", headers=headers)
        assert '"url": "openapi.json"' in res.text
        assert "/api/v3/openapi.json" not in res.text


def test_docs_disable_hosted_agent():
    assert '"agent": {"disabled": true}' in client.get("/docs").text


def test_redoc_fallback():
    res = client.get("/redoc")
    assert res.status_code == 200
    assert "openapi.json" in res.text


def test_spec_says_in_development():
    from api.app import app as api_app

    info = api_app.openapi()["info"]
    assert info["title"] == "Macrostrat API v3"
    assert "in development" in info["description"]
