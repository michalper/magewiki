import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.models import PackagistCache
from app.scanner.packagist_cache import fetch_many_with_cache, get_cached, set_cached


@pytest.mark.asyncio
async def test_get_cached_returns_none_for_an_unknown_key(db_session):
    assert await get_cached(db_session, f"unknown-{uuid.uuid4().hex[:8]}") is None


@pytest.mark.asyncio
async def test_set_then_get_cached_round_trips(db_session):
    key = f"p2:vendor/pkg-{uuid.uuid4().hex[:8]}"
    await set_cached(db_session, key, {"packages": {"vendor/pkg": []}})

    assert await get_cached(db_session, key) == {"packages": {"vendor/pkg": []}}


@pytest.mark.asyncio
async def test_get_cached_returns_none_once_the_ttl_has_expired(db_session):
    key = f"p2:vendor/pkg-{uuid.uuid4().hex[:8]}"
    db_session.add(
        PackagistCache(
            cache_key=key, response_json={"stale": True}, fetched_at=datetime.now(UTC) - timedelta(hours=25)
        )
    )
    await db_session.commit()

    assert await get_cached(db_session, key) is None


@pytest.mark.asyncio
async def test_a_failed_fetch_falls_back_to_the_expired_answer(db_session):
    """A Packagist outage must not make known advisories disappear."""
    known, unknown = (f"vendor/{name}-{uuid.uuid4().hex[:8]}" for name in ("known", "unknown"))
    fetched_at = datetime.now(UTC) - timedelta(hours=25)
    db_session.add(PackagistCache(cache_key=known, response_json={"old": True}, fetched_at=fetched_at))
    await db_session.commit()

    async def failing_fetch(key):
        return None

    unreachable: set[str] = set()
    result = await fetch_many_with_cache(db_session, [known, unknown], str, failing_fetch, unreachable)

    assert result == {known: {"old": True}}
    assert unreachable == {unknown}
    # Still expired, so the next scan asks Packagist again.
    assert await get_cached(db_session, known) is None


@pytest.mark.asyncio
async def test_a_successful_fetch_replaces_the_expired_answer(db_session):
    key = f"vendor/pkg-{uuid.uuid4().hex[:8]}"
    db_session.add(
        PackagistCache(cache_key=key, response_json={"old": True}, fetched_at=datetime.now(UTC) - timedelta(hours=25))
    )
    await db_session.commit()

    async def fetch(key):
        return {"new": True}

    assert await fetch_many_with_cache(db_session, [key], str, fetch) == {key: {"new": True}}
