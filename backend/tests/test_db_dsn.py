"""DATABASE_URL validation in _build_pool — the deploy-time failure mode where a
host's env-var UI delivers a blank or malformed value. These raise a clear error
before asyncpg ever sees the string; no database needed.
"""

import pytest

from app.config import Config
from app.storage import db


async def _build_with(monkeypatch, value: str):
    monkeypatch.setattr(db, "get_config", lambda: Config(database_url=value))
    return await db._build_pool()


async def test_blank_dsn_raises_clear_not_set(monkeypatch):
    with pytest.raises(RuntimeError, match="not set"):
        await _build_with(monkeypatch, "   \n")


async def test_malformed_dsn_reports_scheme(monkeypatch):
    with pytest.raises(RuntimeError, match="malformed"):
        await _build_with(monkeypatch, "postgres.icfmhkhf:pw@host:5432/postgres")


async def test_wrong_scheme_reports_scheme(monkeypatch):
    with pytest.raises(RuntimeError, match="malformed"):
        await _build_with(monkeypatch, "https://not-a-postgres-url")
