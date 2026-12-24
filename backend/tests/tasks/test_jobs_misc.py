from pathlib import Path

import httpx
import pytest
from arq import Retry
from sqlalchemy import select, update

from app.models import Chunk, PhpClass, PhpClassMethod
from app.scanner.alerts import ALERT_RETRY_SECONDS
from app.scanner.magento_github import GitHubUnavailableError
from app.scanner.orchestrator import ScanAlreadyInProgressError
from app.tasks import jobs as jobs_module
from app.tasks.jobs import (
    SCAN_RETRY_SECONDS,
    embed_chunks,
    refresh_magento_release_cache,
    resend_quality_alert,
    scan_repository_job,
)
from tests.tasks.test_jobs_embed_chunks import _fake_embed_texts_batch, _reach_embedding_state


@pytest.mark.asyncio
async def test_embed_chunks_falls_back_to_empty_source_when_a_method_file_is_unreadable(
    demo_store_path: Path, db_session, monkeypatch
):
    module = await _reach_embedding_state(demo_store_path, db_session, monkeypatch)

    # Deterministic, not "whichever row Postgres happens to return first" --
    # without an explicit order_by + limit, a module with more than one
    # plugin class (or more than one method chunk below) could pick a
    # *different* plugin_class than the method_chunk query picks, making
    # this test's actual pass/fail depend on an undefined row order rather
    # than the real "unreadable file" behavior it's meant to exercise. Real,
    # observed flake: CI once picked a method_chunk from an unrelated,
    # perfectly-readable class and failed with its real source text instead
    # of the empty-source fallback.
    plugin_class = await db_session.scalar(
        select(PhpClass)
        .where(PhpClass.module_id == module.id, PhpClass.is_plugin.is_(True))
        .order_by(PhpClass.id)
        .limit(1)
    )
    await db_session.execute(
        update(PhpClass).where(PhpClass.id == plugin_class.id).values(file_path="NoSuchFile/DoesNotExist.php")
    )
    await db_session.commit()

    call_log: list[str] = []
    monkeypatch.setattr("app.tasks.jobs.embed_texts_batch", _fake_embed_texts_batch(call_log))

    await embed_chunks(None, module.id, module.current_hash)

    # Scoped to a method of the specific class whose file was just corrupted
    # above, via its own methods -- not "any method chunk in the module."
    method_chunk = await db_session.scalar(
        select(Chunk)
        .join(PhpClassMethod, Chunk.method_id == PhpClassMethod.id)
        .where(Chunk.module_id == module.id, Chunk.chunk_type == "method", PhpClassMethod.class_id == plugin_class.id)
    )
    assert method_chunk is not None
    # build_method_chunk_text(fqcn, method_name, "") -- empty source, not a crash.
    assert method_chunk.text.endswith("\n\n")


@pytest.mark.asyncio
async def test_scan_repository_job_calls_the_real_scan(demo_store_path: Path, db_session, monkeypatch):
    called = {}

    async def _fake_scan(repo_root, session):
        called["repo_root"] = repo_root

    monkeypatch.setattr(jobs_module, "scan_repository", _fake_scan)

    await scan_repository_job(None, str(demo_store_path))

    assert called["repo_root"] == str(demo_store_path)


@pytest.mark.asyncio
async def test_scan_repository_job_waits_for_a_scan_already_in_progress(monkeypatch):
    async def _raise(repo_root, session):
        raise ScanAlreadyInProgressError(f"a scan of {repo_root} is already in progress")

    monkeypatch.setattr(jobs_module, "scan_repository", _raise)

    with pytest.raises(Retry) as retry:
        await scan_repository_job(None, "/some/path")
    assert retry.value.defer_score == SCAN_RETRY_SECONDS * 1000


@pytest.mark.asyncio
async def test_refresh_magento_release_cache_warns_when_no_release_resolves(monkeypatch, caplog):
    async def _fake_resolve(session):
        return None

    monkeypatch.setattr(jobs_module, "resolve_latest_release", _fake_resolve)

    async def _unexpected_call(*args, **kwargs):
        raise AssertionError("must not be called when no release resolves")

    monkeypatch.setattr(jobs_module, "fetch_release_php_constraint", _unexpected_call)
    monkeypatch.setattr(jobs_module, "fetch_release_component_versions", _unexpected_call)

    with caplog.at_level("WARNING"):
        await refresh_magento_release_cache(None)

    assert "could not resolve the latest Magento release" in caplog.text


@pytest.mark.asyncio
async def test_refresh_magento_release_cache_fetches_and_commits_when_a_release_resolves(monkeypatch):
    calls = []

    async def _fake_resolve(session):
        return "2.4.8"

    async def _fake_php_constraint(session, tag):
        calls.append(("php", tag))
        return ">=8.1"

    async def _fake_component_versions(session, tag):
        calls.append(("components", tag))
        return {"magento/framework": "103.0.0"}

    monkeypatch.setattr(jobs_module, "resolve_latest_release", _fake_resolve)
    monkeypatch.setattr(jobs_module, "fetch_release_php_constraint", _fake_php_constraint)
    monkeypatch.setattr(jobs_module, "fetch_release_component_versions", _fake_component_versions)

    await refresh_magento_release_cache(None)

    assert ("php", "2.4.8") in calls
    assert ("components", "2.4.8") in calls


@pytest.mark.asyncio
async def test_resend_quality_alert_waits_longer_after_each_failure(monkeypatch):
    posts = []

    async def _post(url, payload):
        posts.append((url, payload))
        if len(posts) == 1:
            raise httpx.ConnectError("down")

    monkeypatch.setattr(jobs_module, "post_alert", _post)
    monkeypatch.setattr(jobs_module.settings, "alert_webhook_url", "")
    await resend_quality_alert({"job_try": 1}, {"text": "x"})
    assert posts == []

    monkeypatch.setattr(jobs_module.settings, "alert_webhook_url", "https://example.com/webhook")
    with pytest.raises(Retry) as retry:
        await resend_quality_alert({"job_try": 3}, {"text": "x"})
    assert retry.value.defer_score == 3 * ALERT_RETRY_SECONDS * 1000

    await resend_quality_alert({"job_try": 4}, {"text": "x"})
    assert posts == [("https://example.com/webhook", {"text": "x"})] * 2


@pytest.mark.asyncio
async def test_refresh_magento_release_cache_survives_an_outage(monkeypatch, caplog):
    async def _unavailable(session):
        raise GitHubUnavailableError("boom")

    monkeypatch.setattr(jobs_module, "resolve_latest_release", _unavailable)

    with caplog.at_level("WARNING"):
        await refresh_magento_release_cache(None)

    assert "could not resolve the latest Magento release" in caplog.text
