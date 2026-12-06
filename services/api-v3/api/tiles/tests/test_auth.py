"""The delegated-token guard on guarded layers.

Deliberately database-free: a fake pool stands in for asyncpg so the decision
table (no header / unknown token / wrong scope / right scope) can be exercised
without a container. What needs a real database is the SQL itself, which is
covered by the route tests.
"""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from api.tiles.auth import (
    NEGATIVE_TTL,
    POSITIVE_TTL,
    clear_token_cache,
    hash_token,
    require_layer_scope,
    require_scope,
)

SCOPE = "rasters:emit-minerals"
TOKEN = "aVeryRealLookingDelegatedToken00"


class FakePool:
    """Minimal stand-in for the asyncpg pool.

    `rows` maps a token digest to the value of the `scopes` column. A digest
    that is absent behaves like a token that is unknown or expired, since the
    query filters on `expires_on > now()`.
    """

    def __init__(self, rows: dict):
        self.rows = rows
        self.queries = 0

    def acquire(self):
        return self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def fetchrow(self, query, *params):
        self.queries += 1
        digest = params[0]
        if digest not in self.rows:
            return None
        return {"scopes": self.rows[digest]}


def build_app(pool) -> FastAPI:
    app = FastAPI()
    app.state.pool = pool

    @app.get("/guarded", dependencies=[Depends(require_scope(SCOPE))])
    def guarded():
        return {"ok": True}

    return app


@pytest.fixture(autouse=True)
def _fresh_cache():
    """The cache is module-level, so tests would otherwise leak into each other."""
    clear_token_cache()
    yield
    clear_token_cache()


def client_for(rows) -> tuple[TestClient, FakePool]:
    pool = FakePool(rows)
    return TestClient(build_app(pool)), pool


def get(client, token=None):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return client.get("/guarded", headers=headers)


class TestDecisions:
    def test_no_header_is_401(self):
        client, pool = client_for({})
        response = get(client)
        assert response.status_code == 401
        assert SCOPE in response.json()["detail"]
        # Nothing to look up, so the database is never touched.
        assert pool.queries == 0

    def test_unknown_token_is_401(self):
        client, _ = client_for({})
        response = get(client, TOKEN)
        assert response.status_code == 401
        assert response.json()["detail"] == "Token is unknown or expired"

    def test_a_401_advertises_bearer(self):
        """So a client can tell auth apart from a generic failure."""
        client, _ = client_for({})
        assert "WWW-Authenticate" in get(client).headers
        assert "Bearer" in get(client, TOKEN).headers["WWW-Authenticate"]

    def test_wrong_scope_is_403(self):
        """The token is real, so this is authorization, not authentication."""
        client, _ = client_for({hash_token(TOKEN): ["rasters:something-else"]})
        response = get(client, TOKEN)
        assert response.status_code == 403
        assert SCOPE in response.json()["detail"]

    def test_no_scopes_is_403(self):
        """A token minted without --scope grants nothing, but it does exist."""
        client, _ = client_for({hash_token(TOKEN): None})
        assert get(client, TOKEN).status_code == 403

    def test_right_scope_passes(self):
        client, _ = client_for({hash_token(TOKEN): [SCOPE]})
        response = get(client, TOKEN)
        assert response.status_code == 200
        assert response.json() == {"ok": True}

    def test_extra_scopes_are_fine(self):
        client, _ = client_for({hash_token(TOKEN): ["rasters:other", SCOPE]})
        assert get(client, TOKEN).status_code == 200


class TestLayerScope:
    """The by-name raster route: the shared tile scope, or one layer's own."""

    @staticmethod
    def client(rows):
        app = FastAPI()
        app.state.pool = FakePool(rows)

        @app.get(
            "/rasters/layer/{layer}/info",
            dependencies=[Depends(require_layer_scope("tiles:map"))],
        )
        def info(layer: str):
            return {"layer": layer}

        return TestClient(app)

    def get(self, rows, layer):
        headers = {"Authorization": f"Bearer {TOKEN}"}
        return self.client(rows).get(f"/rasters/layer/{layer}/info", headers=headers)

    def test_shared_scope_reads_any_layer(self):
        rows = {hash_token(TOKEN): ["tiles:map"]}
        assert self.get(rows, "aviris").status_code == 200

    def test_layer_scope_reads_its_layer(self):
        rows = {hash_token(TOKEN): ["rasters:emit-minerals"]}
        assert self.get(rows, "emit-minerals").status_code == 200

    def test_layer_scope_reads_no_other_layer(self):
        rows = {hash_token(TOKEN): ["rasters:emit-minerals"]}
        response = self.get(rows, "aviris")
        assert response.status_code == 403
        assert "rasters:aviris" in response.json()["detail"]


class TestStorage:
    def test_only_the_digest_is_looked_up(self):
        """The raw token must never be what we compare against the database."""
        client, pool = client_for({hash_token(TOKEN): [SCOPE]})
        get(client, TOKEN)
        assert TOKEN not in pool.rows
        assert hash_token(TOKEN) in pool.rows

    def test_digest_is_sha256_hex(self):
        import hashlib

        assert hash_token(TOKEN) == hashlib.sha256(TOKEN.encode()).hexdigest()
        assert len(hash_token(TOKEN)) == 64


class TestCache:
    def test_repeated_requests_hit_the_database_once(self):
        """Otherwise every tile in a map view is a query."""
        client, pool = client_for({hash_token(TOKEN): [SCOPE]})
        for _ in range(5):
            assert get(client, TOKEN).status_code == 200
        assert pool.queries == 1

    def test_failures_are_cached_too(self):
        """A brute-force attempt shouldn't be free database load."""
        client, pool = client_for({})
        for _ in range(5):
            assert get(client, TOKEN).status_code == 401
        assert pool.queries == 1

    def test_failures_expire_sooner_than_successes(self):
        """So a token minted after a failed guess isn't stranded for a minute."""
        assert NEGATIVE_TTL < POSITIVE_TTL


class TestSignedTokens:
    """Short-lived JWTs the website mints over `SECRET_KEY`, or formerly
    `TILESERVER_SECRET_KEY`."""

    KEY = "a-test-tileserver-secret-key-of-reasonable-length"
    SECRET_KEY = "the-shared-secret-key-for-every-part-of-the-api"

    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch):
        monkeypatch.delenv("SECRET_KEY", raising=False)
        monkeypatch.setenv("TILESERVER_SECRET_KEY", self.KEY)
        monkeypatch.delenv("TILESERVER_SECRET_KEY_PREVIOUS", raising=False)

    def mint(self, *, key=None, scope=SCOPE, aud="tileserver", ttl=3600):
        import time

        import jwt

        now = int(time.time())
        claims = {"aud": aud, "scope": scope, "iat": now, "exp": now + ttl}
        return jwt.encode(claims, key or self.KEY, algorithm="HS256")

    def test_right_scope_passes_without_the_database(self):
        client, pool = client_for({})
        assert get(client, self.mint()).status_code == 200
        assert pool.queries == 0

    def test_scopes_are_space_separated(self):
        client, _ = client_for({})
        assert get(client, self.mint(scope=f"tiles:map {SCOPE}")).status_code == 200

    def test_wrong_scope_is_403(self):
        client, _ = client_for({})
        assert get(client, self.mint(scope="tiles:map")).status_code == 403

    def test_expired_is_401(self):
        client, _ = client_for({})
        response = get(client, self.mint(ttl=-120))
        assert response.status_code == 401

    def test_within_the_leeway_passes(self):
        """A token a few seconds past `exp` is clock skew, not expiry."""
        client, _ = client_for({})
        assert get(client, self.mint(ttl=-10)).status_code == 200

    def test_another_audience_is_401(self):
        client, _ = client_for({})
        assert get(client, self.mint(aud="api")).status_code == 401

    def test_another_key_is_401(self):
        client, _ = client_for({})
        assert (
            get(
                client, self.mint(key="not-the-key-at-all-but-long-enough-for-hs256")
            ).status_code
            == 401
        )

    def test_the_previous_key_is_accepted_during_rotation(self, monkeypatch):
        old = self.mint()
        monkeypatch.setenv(
            "TILESERVER_SECRET_KEY", "the-new-key-after-rotation-long-enough-for-hs256"
        )
        monkeypatch.setenv("TILESERVER_SECRET_KEY_PREVIOUS", self.KEY)
        client, _ = client_for({})
        assert get(client, old).status_code == 200

    def test_secret_key_signs_tile_tokens(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", self.SECRET_KEY)
        monkeypatch.delenv("TILESERVER_SECRET_KEY")
        client, pool = client_for({})
        assert get(client, self.mint(key=self.SECRET_KEY)).status_code == 200
        assert pool.queries == 0

    def test_tileserver_key_still_accepted_beside_secret_key(self, monkeypatch):
        monkeypatch.setenv("SECRET_KEY", self.SECRET_KEY)
        client, _ = client_for({})
        assert get(client, self.mint()).status_code == 200

    def test_session_under_secret_key_is_not_a_tile_token(self, monkeypatch):
        """A login session carries no `aud`, so it never verifies as a tile token."""
        import jwt

        monkeypatch.setenv("SECRET_KEY", self.SECRET_KEY)
        session = jwt.encode(
            {"sub": "1", "role": "web_admin", "scope": SCOPE, "exp": 4102444800},
            self.SECRET_KEY,
            algorithm="HS256",
        )
        client, pool = client_for({})
        assert get(client, session).status_code == 401
        assert pool.queries == 1

    def test_no_key_configured_rejects_every_signed_token(self, monkeypatch):
        monkeypatch.delenv("TILESERVER_SECRET_KEY")
        client, pool = client_for({})
        assert get(client, self.mint()).status_code == 401
        # With no key this process cannot tell a signed token from a delegated
        # one, so it offers the digest to the database rather than rejecting on
        # shape. The lookup finds nothing here, hence the 401.
        assert pool.queries == 1


class TestDispatch:
    """Which of the two paths a token takes.

    The kinds are **not** distinguishable by shape. `macrostrat auth
    create-token` mints a JWT signed with `SECRET_KEY`, so a delegated token
    has two dots exactly like a signed one. Choosing the path by counting dots
    sent every delegated token down the signature branch, where it failed
    against the tileserver's key and was rejected with "unknown or expired" —
    without the database ever being consulted.
    """

    KEY = "a-test-tileserver-secret-key-of-reasonable-length"

    @pytest.fixture(autouse=True)
    def _key(self, monkeypatch):
        monkeypatch.setenv("TILESERVER_SECRET_KEY", self.KEY)
        monkeypatch.delenv("TILESERVER_SECRET_KEY_PREVIOUS", raising=False)

    def delegated(self):
        """What `macrostrat auth create-token` actually produces: a JWT signed
        with a *different* key and carrying no `aud`."""
        import jwt

        return jwt.encode(
            {"label": "Colorado School of Mines", "exp": 4102444800},
            "the-signing-key-for-delegated-tokens-not-the-tileservers",
            algorithm="HS256",
        )

    def test_a_jwt_shaped_delegated_token_still_reaches_the_database(self):
        token = self.delegated()
        assert token.count(".") == 2, "the regression depends on this shape"

        client, pool = client_for({hash_token(token): [SCOPE]})
        assert get(client, token).status_code == 200
        assert pool.queries == 1

    def test_a_verifiable_signed_token_never_reaches_the_database(self):
        """The short-circuit still holds: verification is tried first."""
        import time

        import jwt

        now = int(time.time())
        signed = jwt.encode(
            {"aud": "tileserver", "scope": SCOPE, "iat": now, "exp": now + 3600},
            self.KEY,
            algorithm="HS256",
        )
        client, pool = client_for({})
        assert get(client, signed).status_code == 200
        assert pool.queries == 0
