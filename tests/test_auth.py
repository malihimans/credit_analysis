from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, main


@pytest.fixture()
def app_client(tmp_path, monkeypatch, mongo):
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    auth.create_user(mongo, "Employee1", "S3cret-pass!")
    return TestClient(main.app)


def _login(client, username="Employee1", password="S3cret-pass!"):
    return client.post("/api/auth/login", json={"username": username, "password": password})


def test_password_is_salted_and_hashed(mongo):
    auth.create_user(mongo, "Alice", "pw-123")
    stored = mongo.users.find_one({"username_lower": "alice"})["password_hash"]
    assert "pw-123" not in stored and stored.startswith("scrypt$")
    assert auth.verify_password("pw-123", stored)
    assert not auth.verify_password("pw-124", stored)
    assert auth.hash_password("pw-123") != auth.hash_password("pw-123")
    assert not auth.verify_password("x", "garbage")


def test_duplicate_user_is_rejected_case_insensitively(mongo):
    auth.create_user(mongo, "Employee1", "a")
    with pytest.raises(ValueError):
        auth.create_user(mongo, "employee1", "b")


def test_pages_redirect_to_login_when_signed_out(app_client):
    res = app_client.get("/", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"] == "/login?next=%2F"
    res = app_client.get("/dashboard/abcdef123456?x=1", follow_redirects=False)
    assert res.headers["location"] == "/login?next=%2Fdashboard%2Fabcdef123456%3Fx%3D1"
    assert app_client.get("/login").status_code == 200
    assert app_client.get("/static/js/login.js").status_code == 200


@pytest.mark.parametrize("method,path", [
    ("get", "/api/dashboards"), ("get", "/api/dashboards/abcdef123456"), ("get", "/api/dashboards/abcdef123456/csv"),
    ("delete", "/api/dashboards/abcdef123456"), ("post", "/api/spread"), ("post", "/api/spread/upload"),
    ("get", "/api/auth/me"),
])
def test_api_requires_login(app_client, method, path):
    res = getattr(app_client, method)(path)
    assert res.status_code == 401
    assert res.json()["detail"]["code"] == "unauthenticated"


def test_wrong_credentials_are_rejected(app_client):
    for user, pw in [("Employee1", "wrong"), ("Nobody", "S3cret-pass!"), ("Employee1", "s3cret-pass!")]:
        res = _login(app_client, user, pw)
        assert res.status_code == 401 and res.json()["detail"]["code"] == "invalid_credentials"
        assert auth.SESSION_COOKIE not in app_client.cookies
    assert app_client.get("/api/dashboards").status_code == 401


def test_login_and_logout(app_client, mongo):
    res = _login(app_client, "employee1")  # user names are case-insensitive
    assert res.status_code == 200 and res.json() == {"username": "Employee1"}
    cookie = res.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie
    token = app_client.cookies[auth.SESSION_COOKIE]
    assert mongo.sessions.find_one({"_id": token}) is None  # only the hash is stored
    assert mongo.sessions.count_documents({"username": "Employee1"}) == 1

    assert app_client.get("/api/auth/me").json() == {"username": "Employee1"}
    assert app_client.get("/api/dashboards").json() == []
    assert app_client.get("/").status_code == 200
    assert app_client.get("/login", follow_redirects=False).headers["location"] == "/"

    assert app_client.post("/api/auth/logout").status_code == 200
    assert mongo.sessions.count_documents({}) == 0
    app_client.cookies.set(auth.SESSION_COOKIE, token)  # replaying the old cookie must not work
    assert app_client.get("/api/dashboards").status_code == 401


def test_expired_session_is_rejected(app_client, mongo):
    _login(app_client)
    mongo.sessions.update_many({}, {"$set": {"expires_at": datetime.now(timezone.utc) - timedelta(seconds=1)}})
    assert app_client.get("/api/dashboards").status_code == 401


def test_password_reset_signs_user_out(app_client, mongo):
    _login(app_client)
    auth.create_user(mongo, "Employee1", "new-pass", replace=True)
    assert app_client.get("/api/dashboards").status_code == 401
    assert _login(app_client).status_code == 401
    assert _login(app_client, password="new-pass").status_code == 200


def test_database_down_returns_503(app_client, monkeypatch):
    def down():
        raise auth.AuthUnavailable("connection refused")

    monkeypatch.setattr(auth, "get_db", down)
    res = _login(app_client)
    assert res.status_code == 503 and res.json()["detail"]["code"] == "auth_unavailable"
    assert app_client.get("/api/dashboards").status_code == 503
    assert app_client.get("/login").status_code == 200
