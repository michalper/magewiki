import asyncio
import uuid
from datetime import UTC, datetime

import pytest
from arq import Retry
from sqlalchemy import delete

from app.models import Module
from app.tasks import jobs as jobs_module
from app.tasks.jobs import _NIGHTLY_SCAN_CONCURRENCY, nightly_scan_all


async def _make_module(session, repo_root: str, name: str) -> Module:
    module = Module(
        repo_root=repo_root,
        name=name,
        path=".",
        source_type="standalone",
        state="up_to_date",
        current_hash=f"hash-{name}",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


@pytest.mark.asyncio
async def test_nightly_scan_all_rescans_each_distinct_repo_once(db_session, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    repo_a = f"/tmp/nightly-test-a-{suffix}"
    repo_b = f"/tmp/nightly-test-b-{suffix}"

    await _make_module(db_session, repo_a, f"ModuleA1_{suffix}")
    await _make_module(db_session, repo_a, f"ModuleA2_{suffix}")
    await _make_module(db_session, repo_b, f"ModuleB_{suffix}")
    await db_session.commit()

    calls: list[str] = []

    async def fake_scan_repository_job(ctx, repo_root):
        calls.append(repo_root)

    monkeypatch.setattr(jobs_module, "scan_repository_job", fake_scan_repository_job)

    await nightly_scan_all({})

    my_calls = [c for c in calls if c in (repo_a, repo_b)]
    assert sorted(my_calls) == sorted([repo_a, repo_b])  # repo_a called once despite 2 modules

    await db_session.execute(delete(Module).where(Module.repo_root.in_([repo_a, repo_b])))
    await db_session.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [RuntimeError("disk gone"), Retry(defer=30)], ids=["failed", "already being scanned"])
async def test_nightly_scan_all_continues_after_one_repo_fails(db_session, monkeypatch, error):
    suffix = uuid.uuid4().hex[:8]
    bad_repo = f"/tmp/nightly-test-bad-{suffix}"
    good_repo = f"/tmp/nightly-test-good-{suffix}"

    await _make_module(db_session, bad_repo, f"BadModule_{suffix}")
    await _make_module(db_session, good_repo, f"GoodModule_{suffix}")
    await db_session.commit()

    calls: list[str] = []

    async def fake_scan_repository_job(ctx, repo_root):
        calls.append(repo_root)
        if repo_root == bad_repo:
            raise error

    monkeypatch.setattr(jobs_module, "scan_repository_job", fake_scan_repository_job)

    await nightly_scan_all({})  # must not raise

    assert bad_repo in calls
    assert good_repo in calls

    await db_session.execute(delete(Module).where(Module.repo_root.in_([bad_repo, good_repo])))
    await db_session.commit()


@pytest.mark.asyncio
async def test_nightly_scan_all_runs_repos_concurrently_up_to_the_cap(db_session, monkeypatch):
    """Found by a whole-project code review: repos used to be scanned one at a
    time despite each having its own independent advisory lock and DB
    session -- verify real overlap in flight, not just that every repo
    eventually gets called, and that it never exceeds the configured cap."""
    suffix = uuid.uuid4().hex[:8]
    repo_count = _NIGHTLY_SCAN_CONCURRENCY + 2
    repos = [f"/tmp/nightly-test-concurrency-{suffix}-{i}" for i in range(repo_count)]
    for i, repo in enumerate(repos):
        await _make_module(db_session, repo, f"ConcurrencyModule_{suffix}_{i}")
    await db_session.commit()

    in_flight = 0
    max_in_flight = 0
    lock = asyncio.Lock()

    async def fake_scan_repository_job(ctx, repo_root):
        nonlocal in_flight, max_in_flight
        async with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0)  # yield so other scheduled scans can actually overlap
        async with lock:
            in_flight -= 1

    monkeypatch.setattr(jobs_module, "scan_repository_job", fake_scan_repository_job)

    await nightly_scan_all({})

    assert max_in_flight > 1  # genuine overlap, not a sequential loop
    assert max_in_flight <= _NIGHTLY_SCAN_CONCURRENCY

    await db_session.execute(delete(Module).where(Module.repo_root.in_(repos)))
    await db_session.commit()


@pytest.mark.asyncio
async def test_nightly_scan_all_retries_failed_modules_a_bounded_number_of_times(db_session, monkeypatch):
    """One LLM timeout used to leave a module failed until someone ran
    resume-failed by hand. The nightly run now retries it, but stops after a few
    failures in a row so a permanent problem (a bad API key) doesn't bill every
    night forever."""
    suffix = uuid.uuid4().hex[:8]
    repo = f"/tmp/nightly-test-retry-{suffix}"
    retryable = await _make_module(db_session, repo, f"Retryable_{suffix}")
    exhausted = await _make_module(db_session, repo, f"Exhausted_{suffix}")
    healthy = await _make_module(db_session, repo, f"Healthy_{suffix}")
    retryable.state, retryable.retry_count = "failed", 1
    exhausted.state, exhausted.retry_count = "failed", jobs_module._MAX_NIGHTLY_RETRIES
    await db_session.commit()

    async def fake_scan_repository_job(ctx, repo_root):
        pass

    resumed: list[int] = []

    async def fake_resume_modules(modules, session):
        resumed.extend(m.id for m in modules)

    monkeypatch.setattr(jobs_module, "scan_repository_job", fake_scan_repository_job)
    monkeypatch.setattr(jobs_module, "resume_modules", fake_resume_modules)

    await nightly_scan_all({})

    mine = {retryable.id, exhausted.id, healthy.id}
    assert [m for m in resumed if m in mine] == [retryable.id]

    await db_session.execute(delete(Module).where(Module.repo_root == repo))
    await db_session.commit()


@pytest.mark.asyncio
async def test_nightly_scan_all_survives_a_failure_while_retrying_failed_modules(db_session, monkeypatch):
    suffix = uuid.uuid4().hex[:8]
    repo = f"/tmp/nightly-test-retry-error-{suffix}"
    module = await _make_module(db_session, repo, f"Failing_{suffix}")
    module.state = "failed"
    await db_session.commit()

    async def fake_scan_repository_job(ctx, repo_root):
        pass

    async def broken_resume_modules(modules, session):
        raise RuntimeError("redis down")

    monkeypatch.setattr(jobs_module, "scan_repository_job", fake_scan_repository_job)
    monkeypatch.setattr(jobs_module, "resume_modules", broken_resume_modules)

    await nightly_scan_all({})  # must not raise

    await db_session.execute(delete(Module).where(Module.repo_root == repo))
    await db_session.commit()


@pytest.mark.asyncio
async def test_one_outage_counts_as_one_failure_however_many_files_it_hits(db_session):
    """Each failed file used to count as a failure of its own, so an outage
    hitting three files at once left nothing for the nightly retry."""
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, f"/tmp/nightly-test-outage-{suffix}", f"Outage_{suffix}")
    module.state = "analyzing"
    await db_session.commit()

    async def fail_five_jobs():
        for _ in range(5):
            with pytest.raises(RuntimeError):
                async with jobs_module.fail_module_on_error(module.id, module.current_hash):
                    raise RuntimeError("provider down")
        await db_session.refresh(module)

    await fail_five_jobs()
    assert (module.state, module.retry_count) == ("failed", 1)

    module.state = "analyzing"  # what resume_modules does before the next run
    await db_session.commit()
    await fail_five_jobs()
    assert (module.state, module.retry_count) == ("failed", 2)

    await db_session.delete(module)
    await db_session.commit()
