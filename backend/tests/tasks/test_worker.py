import uuid

import pytest
from arq.constants import default_queue_name
from arq.worker import Worker

from app.tasks.jobs import analyze_file, embed_chunks, scan_repository_job, synthesize_module
from app.tasks.queue import get_arq_pool
from app.tasks.worker import SCAN_TIMEOUT_SECONDS, WorkerSettings


def test_worker_settings_registers_every_job_function():
    pipeline = WorkerSettings.functions[:3]
    assert [f.coroutine for f in pipeline] == [analyze_file, synthesize_module, embed_chunks]
    assert all(f.keep_result_s == 0 for f in WorkerSettings.functions)
    assert WorkerSettings.functions[3].coroutine is scan_repository_job


def test_scans_are_not_cut_off_after_arqs_default_five_minutes():
    nightly = next(cj for cj in WorkerSettings.cron_jobs if cj.coroutine.__name__ == "nightly_scan_all")
    assert WorkerSettings.functions[3].timeout_s == nightly.timeout_s == SCAN_TIMEOUT_SECONDS
    assert SCAN_TIMEOUT_SECONDS >= 60 * 60


def test_worker_settings_registers_every_cron_job():
    names = {cj.coroutine.__name__ for cj in WorkerSettings.cron_jobs}
    assert names == {
        "nightly_scan_all",
        "refresh_magento_release_cache",
        "prune_module_history",
        "weekly_fleet_digest",
    }


def test_worker_settings_has_redis_settings_and_a_retry_limit():
    assert WorkerSettings.redis_settings is not None
    assert WorkerSettings.max_tries == 5


@pytest.mark.asyncio
async def test_a_finished_pipeline_job_can_be_enqueued_again_under_the_same_id():
    """arq refuses a job id while its result is retained (default: one hour).
    resume-failed/resume-budget and a rescan of a file reverted to earlier
    content reuse the same ids, so a retained result made them silently do
    nothing and left the module stuck with no job behind it."""
    pool = await get_arq_pool()
    job_id = f"synthesize:-1:{uuid.uuid4().hex}"
    assert await pool.enqueue_job("synthesize_module", -1, "no-such-hash", _job_id=job_id) is not None

    worker = Worker(functions=WorkerSettings.functions, redis_pool=pool, burst=True, poll_delay=0)
    await worker.main()  # burst: runs the queued job, then returns (pool left open, it's shared)

    assert await pool.enqueue_job("synthesize_module", -1, "no-such-hash", _job_id=job_id) is not None
    await pool.zrem(default_queue_name, job_id)
    await pool.delete(f"arq:job:{job_id}")
