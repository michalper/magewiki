from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import delete, select, update

from app.models import AnalysisCache, FileAnalysis, FileHash, Module
from app.scanner.orchestrator import scan_repository
from app.tasks.jobs import analyze_file
from app.tasks.queue import get_arq_pool
from tests.conftest import fake_summarize_file, scan_demo_store


@pytest.mark.asyncio
async def test_analyze_file_calls_llm_once_then_uses_cache(demo_store_path: Path, db_session, monkeypatch):
    module = await scan_demo_store(demo_store_path, db_session)
    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "etc/module.xml")
    )
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash))
    await db_session.commit()

    async def _never_exceeded(session):
        return False

    call_log: list[str] = []
    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", fake_summarize_file(call_log))

    await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, module.current_hash)

    assert call_log == ["etc/module.xml"]

    cache_row = await db_session.scalar(
        select(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash)
    )
    assert cache_row is not None
    assert cache_row.cost_usd == Decimal("0.001000")

    fa = await db_session.scalar(
        select(FileAnalysis).where(FileAnalysis.module_id == module.id, FileAnalysis.relative_path == "etc/module.xml")
    )
    assert fa is not None
    assert fa.cache_id == cache_row.id

    await db_session.refresh(file_hash)
    assert file_hash.analyzed is True

    await db_session.refresh(module)
    assert module.pending_file_count == 6  # 7 total files - 1 just analyzed

    # A duplicate/retried job for the exact same (path, hash) must hit the cache,
    # not call the LLM again, and must not double-decrement pending_file_count.
    await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, module.current_hash)
    assert call_log == ["etc/module.xml"]
    await db_session.refresh(module)
    assert module.pending_file_count == 6


@pytest.mark.asyncio
async def test_analyze_file_pauses_on_budget_exceeded(demo_store_path: Path, db_session, monkeypatch):
    module = await scan_demo_store(demo_store_path, db_session)
    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "composer.json")
    )
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash))
    await db_session.commit()

    async def _always_exceeded(session):
        return True

    call_log: list[str] = []
    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _always_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", fake_summarize_file(call_log))

    await analyze_file(None, module.id, "composer.json", file_hash.content_hash, module.current_hash)

    assert call_log == []  # LLM never called once budget is exceeded
    await db_session.refresh(module)
    assert module.state == "paused_budget"
    await db_session.refresh(file_hash)
    assert file_hash.analyzed is False


@pytest.mark.asyncio
async def test_analyze_file_failure_does_not_clobber_a_newer_scan_generations_state(
    demo_store_path: Path, db_session, monkeypatch
):
    """Regression test: a job that fails AFTER a newer scan generation has already
    completed (module.current_hash changed and state moved on) must not overwrite
    that newer generation's state with 'failed' — the failure belongs to the old,
    now-irrelevant generation.
    """
    module = await scan_demo_store(demo_store_path, db_session)
    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "etc/module.xml")
    )
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash))
    await db_session.commit()
    original_hash = module.current_hash

    async def _never_exceeded(session):
        return False

    async def _race_then_fail(relative_path: str, content: str, **kwargs):
        # Simulate a concurrent, newer scan completing while this (now-stale) job
        # was still in flight, calling the LLM.
        await db_session.execute(
            update(Module).where(Module.id == module.id).values(current_hash="newer-generation-hash", state="up_to_date")
        )
        await db_session.commit()
        raise RuntimeError("simulated LLM failure in the stale job")

    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", _race_then_fail)

    with pytest.raises(RuntimeError):
        await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, original_hash)

    await db_session.refresh(module)
    assert module.current_hash == "newer-generation-hash"
    assert module.state == "up_to_date"  # not clobbered back to "failed"


@pytest.mark.asyncio
async def test_analyze_file_refuses_a_symlinked_file(demo_store_path: Path, db_session, monkeypatch, tmp_path: Path):
    """Security regression: analyze_file re-reads straight from disk and
    sends the content to an external LLM -- it must refuse a symlink even
    if discovery-time filtering was somehow bypassed (a real symlink to a
    file outside the module, not a mock). Redirects module.repo_root to a
    tmp_path that mirrors the real demo-store module's relative layout for
    one file, replaced here with a symlink.
    """
    module = await scan_demo_store(demo_store_path, db_session)
    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "etc/module.xml")
    )
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash))
    await db_session.commit()

    (tmp_path / "etc").mkdir()
    secret = tmp_path.parent / "secret_outside_module.xml"
    secret.write_text("<!-- SECRET -->")
    (tmp_path / "etc" / "module.xml").symlink_to(secret)
    await db_session.execute(update(Module).where(Module.id == module.id).values(repo_root=str(tmp_path), path="."))
    await db_session.commit()

    async def _never_exceeded(session):
        return False

    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)

    with pytest.raises(ValueError, match="symlink"):
        await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, module.current_hash)

    await db_session.refresh(module)
    assert module.state == "failed"
    assert "symlink" in module.last_error

    # This test redirected the shared demo-store module's own repo_root to
    # tmp_path above -- left in place, the next test's scan_demo_store()
    # can no longer find this row by the *real* demo-store repo_root to
    # clean it up first, leaving it (and its cache-linked children) behind
    # to collide with a later test's own cleanup.
    await db_session.execute(delete(Module).where(Module.id == module.id))
    await db_session.commit()


@pytest.mark.asyncio
async def test_analyze_file_noop_on_stale_scan_generation(demo_store_path: Path, db_session):
    module = await scan_demo_store(demo_store_path, db_session)

    # A job carrying a module_current_hash that no longer matches the module's
    # current_hash came from a scan generation that's since been superseded.
    await analyze_file(None, module.id, "etc/module.xml", "deadbeef", "stale-generation-hash")

    await db_session.refresh(module)
    assert module.pending_file_count == 7  # untouched


@pytest.mark.asyncio
@pytest.mark.parametrize("stopped_state", ["failed", "paused_budget"])
async def test_analyze_file_keeps_a_stopped_state_until_the_last_file_is_done(
    demo_store_path: Path, db_session, monkeypatch, stopped_state: str
):
    """A file finishing after a sibling failed (or hit the budget) must not flip
    the module back to "analyzing" while files are outstanding: the nightly
    retry and resume-budget find modules by that state."""
    module = await scan_demo_store(demo_store_path, db_session)

    async def _never_exceeded(session):
        return False

    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", fake_summarize_file())

    await db_session.execute(update(Module).where(Module.id == module.id).values(state=stopped_state))
    await db_session.commit()

    file_hashes = (await db_session.scalars(select(FileHash).where(FileHash.module_id == module.id))).all()
    todo = [(fh.relative_path, fh.content_hash) for fh in file_hashes]
    for relative_path, content_hash in todo[:-1]:
        await analyze_file(None, module.id, relative_path, content_hash, module.current_hash)
    await db_session.refresh(module)
    assert (module.state, module.pending_file_count) == (stopped_state, 1)

    # Nothing is outstanding any more, so the module moves on to synthesis.
    await analyze_file(None, module.id, *todo[-1], module.current_hash)
    await db_session.refresh(module)
    assert (module.state, module.pending_file_count) == ("analyzing", 0)


@pytest.mark.asyncio
async def test_analyze_file_finishes_a_module_whose_file_a_superseded_job_already_did(
    demo_store_path: Path, db_session, monkeypatch
):
    """A job from before a rescan can finish a file after the rescan counted it
    as outstanding. The rescan's own job for that file then finds it done, and
    must still notice that nothing is left."""
    module = await scan_demo_store(demo_store_path, db_session)

    async def _never_exceeded(session):
        return False

    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", fake_summarize_file())

    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "etc/module.xml")
    )
    await db_session.execute(update(FileHash).where(FileHash.module_id == module.id).values(analyzed=True))
    await db_session.commit()

    await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, module.current_hash)

    await db_session.refresh(module)
    assert (module.state, module.pending_file_count) == ("analyzing", 0)
    queued = {job.job_id for job in await (await get_arq_pool()).queued_jobs()}
    assert f"synthesize:{module.id}:{module.current_hash}" in queued


@pytest.mark.asyncio
async def test_analyze_file_keeps_its_result_when_a_rescan_supersedes_it_midway(
    demo_store_path: Path, db_session, monkeypatch
):
    module = await scan_demo_store(demo_store_path, db_session)
    file_hash = await db_session.scalar(
        select(FileHash).where(FileHash.module_id == module.id, FileHash.relative_path == "etc/module.xml")
    )
    await db_session.execute(delete(AnalysisCache).where(AnalysisCache.content_hash == file_hash.content_hash))
    await db_session.commit()
    original_hash = module.current_hash
    summarize = fake_summarize_file()

    async def _never_exceeded(session):
        return False

    async def _rescan_midway(relative_path: str, content: str, **kwargs):
        await db_session.execute(update(Module).where(Module.id == module.id).values(current_hash="newer", state="pending"))
        await db_session.commit()
        return await summarize(relative_path, content, **kwargs)

    monkeypatch.setattr("app.tasks.jobs.is_budget_exceeded", _never_exceeded)
    monkeypatch.setattr("app.tasks.jobs.summarize_file", _rescan_midway)
    await analyze_file(None, module.id, "etc/module.xml", file_hash.content_hash, original_hash)

    await db_session.refresh(file_hash)
    assert file_hash.analyzed is True
    await db_session.refresh(module)
    assert (module.state, module.pending_file_count) == ("pending", 7)  # the newer scan's own jobs move these


@pytest.mark.asyncio
async def test_a_rescan_does_not_rewrite_rows_of_unchanged_files(demo_store_path: Path, db_session):
    """Rewriting them would undo the analyzed flag set by a job running meanwhile."""
    module = await scan_demo_store(demo_store_path, db_session)
    row_ids = select(FileHash.id).where(FileHash.module_id == module.id)
    before = set(await db_session.scalars(row_ids))

    await scan_repository(module.repo_root, db_session)

    assert set(await db_session.scalars(row_ids)) == before
