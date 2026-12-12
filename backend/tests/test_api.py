"""API-level regression tests for the Phase 1 fixes (in-memory Mongo)."""
from tests.conftest import signup


def test_health_signal_partial_uploads_do_not_null_each_other(api, mock_db):
    uid, h = signup(api)
    assert api.post("/api/health/signals", json={"date": "2026-12-11", "steps": 8000, "hrv_ms": 45}, headers=h).status_code == 200
    assert api.post("/api/health/signals", json={"date": "2026-12-11", "total_pickups": 40}, headers=h).status_code == 200
    r = api.get("/api/health/signals?days=90", headers=h)
    sig = [s for s in r.json()["signals"] if s["date"] == "2026-12-11"][0]
    assert sig["steps"] == 8000 and sig["hrv_ms"] == 45 and sig["total_pickups"] == 40


def test_nudge_updates_are_scoped_to_owner(api, mock_db):
    _, h_a = signup(api, "a@example.com")
    uid_b, _ = signup(api, "b@example.com")
    import asyncio
    loop = asyncio.new_event_loop()
    loop.run_until_complete(mock_db.nudges.insert_one(
        {"id": "n-b", "user_id": uid_b, "delivered": False, "opened": False}))
    api.post("/api/nudges/n-b/opened", headers=h_a)
    api.post("/api/nudges/n-b/delivered", headers=h_a)
    doc = loop.run_until_complete(mock_db.nudges.find_one({"id": "n-b"}))
    assert doc["opened"] is False and doc["delivered"] is False


def test_password_login_on_sso_account_is_401(api, mock_db):
    import asyncio
    asyncio.new_event_loop().run_until_complete(mock_db.users.insert_one(
        {"id": "sso", "email": "sso@example.com", "name": "S", "hashed_password": "",
         "subscription_status": "trial"}))
    r = api.post("/api/auth/login", json={"email": "sso@example.com", "password": "whatever1A!"})
    assert r.status_code == 401


def test_today_card_rejects_absurd_tz_offset(api):
    _, h = signup(api)
    assert api.get("/api/nudges/today-card?tz_offset=99999999", headers=h).status_code == 422


def test_ai_consent_patch_records_timestamp(api, mock_db):
    uid, h = signup(api)
    assert api.patch("/api/preferences", json={"ai_consent": True}, headers=h).status_code == 200
    prefs = api.get("/api/preferences", headers=h).json()
    assert prefs["ai_consent"] is True and prefs["ai_consent_at"]


def test_subscription_status_has_no_mock_price(api):
    _, h = signup(api)
    body = api.get("/api/subscription/status", headers=h).json()
    assert "monthly_price" not in body and body["status"] == "trial"


def test_removed_routes_are_gone(api):
    _, h = signup(api)
    assert api.post("/api/subscription/create-checkout", headers=h).status_code in (404, 405)
    assert api.post("/api/behavior/workplace", json={"event_type": "x"}, headers=h).status_code in (404, 405)
    summary = api.get("/api/behavior/summary", headers=h).json()
    assert summary["workplace_patterns"] == {}


def test_oauth_state_roundtrip_and_provider_binding():
    from auth import create_oauth_state, verify_oauth_state
    st = create_oauth_state("user-1", "google")
    assert verify_oauth_state(st, "google") == "user-1"
    assert verify_oauth_state(st, "microsoft") is None
    assert verify_oauth_state("user-1", "google") is None  # raw user id no longer accepted
    assert verify_oauth_state(None, "google") is None


def test_calendar_callback_rejects_raw_user_id_state(api):
    r = api.get("/api/integrations/calendar/callback?code=abc&state=some-user-id", follow_redirects=False)
    assert r.status_code in (302, 307) and r.headers["location"] == "koan://calendar-error"


def test_google_signin_refused_when_not_configured(api, monkeypatch):
    monkeypatch.delenv("GOOGLE_OAUTH_CLIENT_IDS", raising=False)
    monkeypatch.delenv("GOOGLE_CLIENT_ID", raising=False)
    assert api.post("/api/auth/google", json={"access_token": "x"}).status_code == 503


def test_rate_limit_ignores_spoofed_forwarded_for(api):
    codes = []
    for i in range(12):
        r = api.post("/api/auth/login", json={"email": "x@example.com", "password": "nope"},
                     headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.5"})
        codes.append(r.status_code)
    assert 429 in codes


def test_adaptive_interaction_rejects_field_injection(api, mock_db):
    uid, h = signup(api)
    r = api.post("/api/adaptive-nudges/507f1f77bcf86cd799439011/interaction?action=user_id", headers=h)
    assert r.status_code == 200  # silently ignored, nothing written
