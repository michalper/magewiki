import asyncio
import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from arq.constants import default_queue_name, job_key_prefix
from sqlalchemy import delete, select

from app.models import FileHash, Module
from app.tasks import jobs as jobs_module
from app.tasks.jobs import fail_module_on_error, resume_stranded_modules
from app.tasks.queue import analyze_job_id, get_arq_pool

REPO_ROOT = "/tmp/resume-stranded-test"


@pytest_asyncio.fixture
async def make_module(db_session):
    async def make(state: str) -> tuple[Module, str]:
        """A module with one file still to analyze, and the id of that file's job."""
        module = Module(
            repo_root=REPO_ROOT,
            name=f"Stranded_{uuid.uuid4().hex[:8]}",
            path=".",
            source_type="standalone",
            state=state,
            current_hash="module-hash",
            last_scanned_at=datetime.now(UTC),
        )
        db_session.add(module)
        await db_session.flush()
        db_session.add(FileHash(module_id=module.id, relative_path="a.php", content_hash="h", analyzed=False))
        await db_session.commit()
        return module, analyze_job_id(module.id, "module-hash", "a.php", "h")

    pool = await get_arq_pool()
    await pool.flushdb()
    yield make
    await pool.flushdb()
    await db_session.execute(delete(Module).where(Module.repo_root == REPO_ROOT))
    await db_session.commit()


async def _queued_ids(*modules: Module) -> set[str]:
    """Only these modules' jobs: other tests leave unfinished modules behind."""
    pool = await get_arq_pool()
    queued = [job_id.decode() for job_id in await pool.zrange(default_queue_name, 0, -1)]
    return {job_id for job_id in queued if job_id.split(":")[1] in {str(m.id) for m in modules}}


def _budget(monkeypatch, *, exceeded: bool) -> None:
    async def is_budget_exceeded(_session):
        return exceeded

    monkeypatch.setattr(jobs_module, "is_budget_exceeded", is_budget_exceeded)


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["pending", "analyzing", "embedding"])
async def test_a_module_whose_jobs_are_gone_is_continued(make_module, state):
    module, job_id = await make_module(state)

    await resume_stranded_modules({})

    assert await _queued_ids(module) == {job_id}


@pytest.mark.asyncio
async def test_a_module_with_a_job_left_and_finished_or_failed_ones_are_left_alone(db_session, make_module):
    waiting, job_id = await make_module("pending")
    finished, _ = await make_module("up_to_date")
    failed, _ = await make_module("failed")  # nightly_scan_all retries these, a limited number of times
    pool = await get_arq_pool()
    await pool.set(job_key_prefix + job_id, b"queued")
    await pool.set(f"{job_key_prefix}some-other-job", b"queued")

    await resume_stranded_modules({})

    assert await _queued_ids(waiting, finished, failed) == set()
    assert await db_session.scalar(select(Module.state).where(Module.id == waiting.id)) == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("exceeded", [True, False])
async def test_paused_modules_continue_once_there_is_budget_again(make_module, monkeypatch, exceeded):
    module, job_id = await make_module("paused_budget")
    _budget(monkeypatch, exceeded=exceeded)

    await resume_stranded_modules({})

    assert await _queued_ids(module) == (set() if exceeded else {job_id})


@pytest.mark.asyncio
async def test_a_job_without_an_answer_fails_its_module_with_a_reason(db_session, make_module, monkeypatch):
    module, _job_id = await make_module("analyzing")
    monkeypatch.setattr(jobs_module, "AI_JOB_TIMEOUT_SECONDS", 0.05)

    with pytest.raises(TimeoutError):
        async with fail_module_on_error(module.id, "module-hash"):
            await asyncio.sleep(5)

    await db_session.refresh(module)
    assert (module.state, module.retry_count) == ("failed", 1)
    assert module.last_error is not None
    assert module.last_error.startswith("No answer within")
