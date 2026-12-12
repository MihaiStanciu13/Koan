"""Test setup: env vars before any app import, and an in-memory Mongo
(mongomock-motor) swapped into every module that holds a `db` handle."""
import os
import sys
from pathlib import Path

os.environ.setdefault("MONGO_URL", "mongodb://localhost:27017")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.pop("RAILWAY_ENVIRONMENT_NAME", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest
from mongomock_motor import AsyncMongoMockClient


@pytest.fixture
def mock_db(monkeypatch):
    db = AsyncMongoMockClient()["koan_test"]
    import auth
    monkeypatch.setattr(auth, "db", db)
    for name in ("server", "behavioral_monitor", "subscription"):
        if name in sys.modules:
            monkeypatch.setattr(sys.modules[name], "db", db)
    return db


@pytest.fixture
def api(mock_db):
    """FastAPI TestClient without lifespan (no scheduler, no real Mongo)."""
    import server
    from fastapi.testclient import TestClient
    import behavioral_monitor, subscription  # noqa: F401  (ensure patched)
    for mod in (server, behavioral_monitor, subscription):
        mod.db = mock_db
    server._rate_store.clear()
    return TestClient(server.app)


def signup(api, email="a@example.com"):
    r = api.post("/api/auth/signup", json={"email": email, "password": "Passw0rd!x", "name": "A"})
    assert r.status_code == 200, r.text
    body = r.json()
    return body["user"]["id"], {"Authorization": f"Bearer {body['access_token']}"}
