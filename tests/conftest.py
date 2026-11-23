import mongomock
import pytest

from app import auth


@pytest.fixture()
def mongo(monkeypatch):
    """In-memory MongoDB stand-in for the users and sessions collections."""
    db = mongomock.MongoClient(tz_aware=True)["financial_spreading_test"]
    auth.ensure_indexes(db)
    monkeypatch.setattr(auth, "_db", db)
    return db
