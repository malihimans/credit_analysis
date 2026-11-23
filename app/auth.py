"""User accounts and login sessions stored in MongoDB."""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from fastapi import HTTPException, Request
from pymongo import ASCENDING, MongoClient
from pymongo.database import Database
from pymongo.errors import DuplicateKeyError, PyMongoError

MONGODB_URI = os.environ.get("MONGODB_URI", "mongodb://localhost:27017")
MONGODB_DB = os.environ.get("MONGODB_DB", "financial_spreading")
SESSION_COOKIE = "fs_session"
SESSION_TTL = timedelta(hours=12)

# scrypt cost parameters (N=2^14, r=8, p=1): about 16 MB of memory per hash.
_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**14, 8, 1

_db: Database | None = None


class AuthUnavailable(Exception):
    """MongoDB could not be reached."""


def get_db() -> Database:
    global _db
    if _db is None:
        client = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=3000, tz_aware=True)
        db = client[MONGODB_DB]
        try:
            ensure_indexes(db)
        except PyMongoError as exc:
            client.close()
            raise AuthUnavailable(str(exc)) from exc
        _db = db
    return _db


def ensure_indexes(db: Database) -> None:
    db.users.create_index([("username_lower", ASCENDING)], unique=True)
    db.sessions.create_index([("expires_at", ASCENDING)], expireAfterSeconds=0)


# ---------------------------------------------------------------- passwords

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P)
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${b64(salt)}${b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, n, r, p, salt, digest = stored.split("$")
        if algo != "scrypt":
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


# Verifying against a dummy hash for unknown users keeps the response time the same,
# so the login form does not reveal which usernames exist.
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))


# ---------------------------------------------------------------- users

def create_user(db: Database, username: str, password: str, *, replace: bool = False) -> None:
    username = username.strip()
    if not username or not password:
        raise ValueError("Username and password are required.")
    doc = {
        "username": username,
        "username_lower": username.lower(),
        "password_hash": hash_password(password),
    }
    now = datetime.now(timezone.utc)
    if replace:
        db.users.update_one(
            {"username_lower": doc["username_lower"]},
            {"$set": {**doc, "updated_at": now}, "$setOnInsert": {"created_at": now}},
            upsert=True,
        )
        # A password reset signs the user out everywhere.
        db.sessions.delete_many({"username_lower": doc["username_lower"]})
        return
    try:
        db.users.insert_one({**doc, "created_at": now})
    except DuplicateKeyError as exc:
        raise ValueError(f"User {username!r} already exists.") from exc


def authenticate(db: Database, username: str, password: str) -> str | None:
    """Return the stored username when the credentials are valid."""
    user = db.users.find_one({"username_lower": username.strip().lower()})
    if user is None:
        verify_password(password, _DUMMY_HASH)
        return None
    return user["username"] if verify_password(password, user["password_hash"]) else None


# ---------------------------------------------------------------- sessions

def _token_id(token: str) -> str:
    # Only a hash of the cookie value is stored, so a database dump cannot be replayed as sessions.
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(db: Database, username: str) -> str:
    token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    db.sessions.insert_one({
        "_id": _token_id(token),
        "username": username,
        "username_lower": username.lower(),
        "created_at": now,
        "expires_at": now + SESSION_TTL,
    })
    return token


def session_user(db: Database, token: str | None) -> str | None:
    if not token:
        return None
    s = db.sessions.find_one({"_id": _token_id(token)})
    if s is None:
        return None
    expires = s["expires_at"]
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    # MongoDB's TTL monitor only runs about once a minute, so check expiry here too.
    if expires <= datetime.now(timezone.utc):
        return None
    return s["username"]


def delete_session(db: Database, token: str | None) -> None:
    if token:
        db.sessions.delete_one({"_id": _token_id(token)})


# ---------------------------------------------------------------- FastAPI dependencies

def unavailable_error() -> HTTPException:
    return HTTPException(503, {"code": "auth_unavailable",
                               "message": "The login service is unavailable (database not reachable)."})


def current_user(request: Request) -> str | None:
    try:
        return session_user(get_db(), request.cookies.get(SESSION_COOKIE))
    except (AuthUnavailable, PyMongoError) as exc:
        raise unavailable_error() from exc


def require_api_user(request: Request) -> str:
    user = current_user(request)
    if user is None:
        raise HTTPException(401, {"code": "unauthenticated", "message": "Please log in."})
    return user


def require_page_user(request: Request) -> str:
    user = current_user(request)
    if user is None:
        target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        raise HTTPException(303, headers={"Location": f"/login?next={quote(target, safe='')}"})
    return user
