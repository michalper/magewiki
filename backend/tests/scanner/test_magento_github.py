import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import delete

from app.config import settings
from app.models import PackagistCache
from app.scanner.magento_github import (
    GitHubUnavailableError,
    fetch_release_component_versions,
    fetch_release_php_constraint,
    resolve_latest_release,
)


class _FakeResponse:
    def __init__(self, json_data: dict | list, status_code: int = 200):
        self._json = json_data
        self.status_code = status_code

    def raise_for_status(self) -> None:
        pass

    def json(self) -> dict | list:
        return self._json


class _FakeAsyncClient:
    def __init__(self, responses: dict[str, dict | list | int], *args, **kwargs):
        # Maps a URL substring to either a JSON body (200) or an int status code.
        self._responses = responses
        self.calls: list[str] = []
        # Captured so a test can assert on the real headers/timeout the
        # production code actually constructed httpx.AsyncClient(...) with --
        # every monkeypatch below must forward **k here, not discard it.
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def get(self, url, *a, **k):
        self.calls.append(url)
        for key, value in self._responses.items():
            if key in url:
                if isinstance(value, int):
                    return _FakeResponse({}, status_code=value)
                return _FakeResponse(value)
        raise AssertionError(f"unexpected URL: {url}")


def _capturing_client_factory(responses: dict[str, dict | list | int]) -> tuple[object, list[_FakeAsyncClient]]:
    """A monkeypatch target for app.scanner.magento_github.httpx.AsyncClient
    that forwards the real constructor kwargs (headers, timeout) into the
    fake client instead of discarding them, and records every instance
    created so a test can inspect the most recent real call's headers.
    """
    created: list[_FakeAsyncClient] = []

    def factory(*args, **kwargs):
        client = _FakeAsyncClient(responses, *args, **kwargs)
        created.append(client)
        return client

    return factory, created


async def _clear_cache(session, *cache_keys: str) -> None:
    for key in cache_keys:
        await session.execute(delete(PackagistCache).where(PackagistCache.cache_key == key))
    await session.commit()


@pytest.mark.asyncio
async def test_resolve_latest_release_returns_none_without_a_stable_release(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:latest-stable-release")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: _FakeAsyncClient({"/releases": [{"tag_name": "2.4.10-alpha1"}, {}]})
    )

    assert await resolve_latest_release(db_session) is None


@pytest.mark.asyncio
async def test_resolve_latest_release_takes_the_highest_stable_version(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:latest-stable-release")
    tags = ["2.4.11-alpha1", "2.4.8-p12", "2.4.10", "2.4.10-p2", "2.4.10-beta3", "2.4.9-p11"]
    client = _FakeAsyncClient({"/releases": [{"tag_name": tag} for tag in tags]})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: client)

    assert await resolve_latest_release(db_session) == "2.4.10-p2"


@pytest.mark.asyncio
async def test_resolve_latest_release_caches_the_tag(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:latest-stable-release")
    client = _FakeAsyncClient({"/releases": [{"tag_name": "2.4.8"}]})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: client)

    first = await resolve_latest_release(db_session)
    second = await resolve_latest_release(db_session)

    assert first == second == "2.4.8"
    assert len(client.calls) == 1  # second call served from cache


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_returns_none_on_a_404(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: _FakeAsyncClient({"composer.json": 404})
    )

    assert await fetch_release_php_constraint(db_session, "2.4.8") is None


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_returns_none_when_require_is_missing(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient",
        lambda *a, **k: _FakeAsyncClient({"composer.json": {"name": "magento/magento2"}}),
    )

    assert await fetch_release_php_constraint(db_session, "2.4.8") is None


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_returns_the_real_constraint(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient",
        lambda *a, **k: _FakeAsyncClient({"composer.json": {"require": {"php": "~8.1.0||~8.2.0"}}}),
    )

    assert await fetch_release_php_constraint(db_session, "2.4.8") == "~8.1.0||~8.2.0"


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_uses_the_cache_on_a_second_call(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    client = _FakeAsyncClient({"composer.json": {"require": {"php": "~8.2.0"}}})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: client)

    first = await fetch_release_php_constraint(db_session, "2.4.8")
    second = await fetch_release_php_constraint(db_session, "2.4.8")

    assert first == second == "~8.2.0"
    assert len(client.calls) == 1


@pytest.mark.asyncio
async def test_fetch_release_component_versions_returns_empty_on_a_404(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: _FakeAsyncClient({"composer.json": 404})
    )

    assert await fetch_release_component_versions(db_session, "2.4.8") == {}


@pytest.mark.asyncio
async def test_fetch_release_component_versions_returns_empty_when_replace_is_missing(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient",
        lambda *a, **k: _FakeAsyncClient({"composer.json": {"name": "magento/magento2"}}),
    )

    assert await fetch_release_component_versions(db_session, "2.4.8") == {}


@pytest.mark.asyncio
async def test_fetch_release_component_versions_filters_to_magento_packages(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(
        "app.scanner.magento_github.httpx.AsyncClient",
        lambda *a, **k: _FakeAsyncClient(
            {
                "composer.json": {
                    "replace": {
                        "magento/framework": "103.0.0",
                        "symfony/console": "6.4.0",
                    }
                }
            }
        ),
    )

    assert await fetch_release_component_versions(db_session, "2.4.8") == {"magento/framework": "103.0.0"}


class _NotJsonClient(_FakeAsyncClient):
    """200 with a page instead of JSON, e.g. from a proxy."""

    async def get(self, url, *a, **k):
        response = _FakeResponse({})
        response.json = lambda: json.loads("<html>")
        return response


class _RaisingClient(_FakeAsyncClient):
    async def get(self, *a, **k):
        raise httpx.ConnectError("connection refused")


@pytest.mark.asyncio
@pytest.mark.parametrize("client", [_NotJsonClient, _RaisingClient])
async def test_without_an_answer_the_expired_one_is_used(db_session, monkeypatch, client):
    """Otherwise every blocking upgrade finding disappeared during an outage."""
    release_key, composer_key = "magento-github:latest-stable-release", "magento-github:2.4.8:composer.json"
    await _clear_cache(db_session, release_key, composer_key)
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: client({}))

    with pytest.raises(GitHubUnavailableError):
        await resolve_latest_release(db_session)
    with pytest.raises(GitHubUnavailableError):
        await fetch_release_php_constraint(db_session, "2.4.8")

    long_ago = datetime.now(UTC) - timedelta(days=30)
    for key, answer in ((release_key, {"tag_name": "2.4.8"}), (composer_key, {"require": {"php": "~8.3.0"}})):
        db_session.add(PackagistCache(cache_key=key, response_json=answer, fetched_at=long_ago))
    await db_session.commit()

    assert await resolve_latest_release(db_session) == "2.4.8"
    assert await fetch_release_php_constraint(db_session, "2.4.8") == "~8.3.0"
    await _clear_cache(db_session, release_key, composer_key)


@pytest.mark.asyncio
async def test_a_version_cannot_change_the_address(db_session, monkeypatch):
    client = _FakeAsyncClient({"composer.json": 404})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", lambda *a, **k: client)

    assert await fetch_release_php_constraint(db_session, "2.4.6/../2.4.9") is None
    assert client.calls[0].endswith("/magento2/2.4.6%2F..%2F2.4.9/composer.json")


@pytest.mark.asyncio
async def test_resolve_latest_release_sends_no_authorization_header_by_default(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:latest-stable-release")
    monkeypatch.setattr(settings, "github_token", "")
    factory, created = _capturing_client_factory({"/releases": [{"tag_name": "2.4.8"}]})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", factory)

    await resolve_latest_release(db_session)

    assert "Authorization" not in created[0].kwargs["headers"]


@pytest.mark.asyncio
async def test_resolve_latest_release_sends_a_bearer_token_when_configured(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:latest-stable-release")
    monkeypatch.setattr(settings, "github_token", "ghp_test_token_123")
    factory, created = _capturing_client_factory({"/releases": [{"tag_name": "2.4.8"}]})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", factory)

    await resolve_latest_release(db_session)

    assert created[0].kwargs["headers"]["Authorization"] == "Bearer ghp_test_token_123"


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_sends_a_bearer_token_when_configured(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(settings, "github_token", "ghp_test_token_123")
    factory, created = _capturing_client_factory({"composer.json": {"require": {"php": "~8.2.0"}}})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", factory)

    await fetch_release_php_constraint(db_session, "2.4.8")

    assert created[0].kwargs["headers"]["Authorization"] == "Bearer ghp_test_token_123"


@pytest.mark.asyncio
async def test_fetch_release_php_constraint_sends_no_authorization_header_by_default(db_session, monkeypatch):
    await _clear_cache(db_session, "magento-github:2.4.8:composer.json")
    monkeypatch.setattr(settings, "github_token", "")
    factory, created = _capturing_client_factory({"composer.json": {"require": {"php": "~8.2.0"}}})
    monkeypatch.setattr("app.scanner.magento_github.httpx.AsyncClient", factory)

    await fetch_release_php_constraint(db_session, "2.4.8")

    assert "Authorization" not in created[0].kwargs["headers"]
