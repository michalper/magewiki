import asyncio
from typing import Any, ClassVar

from arq import cron
from arq.connections import RedisSettings
from arq.constants import in_progress_key_prefix
from arq.cron import CronJob
from arq.typing import WorkerCoroutine
from arq.worker import Function, func

from app.config import settings
from app.scanner.alerts import ALERT_MAX_TRIES
from app.tasks.jobs import (
    AI_JOB_TIMEOUT_SECONDS,
    SCAN_RETRY_SECONDS,
    analyze_file,
    embed_chunks,
    nightly_scan_all,
    prune_module_history,
    refresh_magento_release_cache,
    resend_quality_alert,
    resume_stranded_modules,
    scan_repository_job,
    synthesize_module,
    weekly_fleet_digest,
)

# arq stops a job after 5 minutes unless told otherwise. A scan with the PHP checks
# of a full Magento takes far longer: it was cut off with 31 of 223 modules saved.
SCAN_TIMEOUT_SECONDS = 4 * 60 * 60

# Later than the jobs' own timeout, which records an error on the module.
_AI_JOB_ARQ_TIMEOUT = AI_JOB_TIMEOUT_SECONDS + 60

# arq locks a running job for as long as the longest timeout of any job, so every
# job of a killed worker would wait 4 hours. Locked for 5 minutes at a time
# instead, and renewed while the job runs.
JOB_LOCK_SECONDS = 5 * 60
JOB_LOCK_RENEW_SECONDS = 60


async def _hold_job_lock(ctx: dict[str, Any]) -> None:
    while True:
        await ctx["redis"].expire(in_progress_key_prefix + ctx["job_id"], JOB_LOCK_SECONDS)
        await asyncio.sleep(JOB_LOCK_RENEW_SECONDS)


async def start_job_lock(ctx: dict[str, Any]) -> None:
    ctx["job_lock"] = asyncio.create_task(_hold_job_lock(ctx))


async def stop_job_lock(ctx: dict[str, Any]) -> None:
    ctx["job_lock"].cancel()


class WorkerSettings:
    # arq reads these as plain class attributes, never instantiates this class with
    # per-instance state — ClassVar documents that's intentional, not the mutable-
    # default-argument footgun RUF012 otherwise exists to catch.
    # keep_result=0 on the pipeline jobs: arq refuses to enqueue a job id while
    # its result is retained (an hour by default), and resume-failed /
    # resume-budget, or a rescan of a file reverted to earlier content, reuse
    # the same ids, so they silently did nothing. Nothing reads these results;
    # a still-queued or running job is deduplicated either way.
    # scan_repository_job too: a push within an hour of the previous one was
    # dropped as a duplicate and its changes stayed unseen until the nightly scan.
    functions: ClassVar[list[WorkerCoroutine | Function]] = [
        func(analyze_file, timeout=_AI_JOB_ARQ_TIMEOUT, keep_result=0),
        func(synthesize_module, timeout=_AI_JOB_ARQ_TIMEOUT, keep_result=0),
        func(embed_chunks, timeout=_AI_JOB_ARQ_TIMEOUT, keep_result=0),
        func(
            scan_repository_job,
            timeout=SCAN_TIMEOUT_SECONDS,
            keep_result=0,
            # It retries while another scan of the same store is running.
            max_tries=SCAN_TIMEOUT_SECONDS // SCAN_RETRY_SECONDS,
        ),
        func(resend_quality_alert, max_tries=ALERT_MAX_TRIES),
    ]
    cron_jobs: ClassVar[list[CronJob]] = [
        cron(nightly_scan_all, hour=3, minute=0, timeout=SCAN_TIMEOUT_SECONDS),
        cron(resume_stranded_modules, minute=set(range(0, 60, 10)), run_at_startup=True),
        cron(refresh_magento_release_cache, hour=2, minute=30),
        cron(prune_module_history, hour=4, minute=0),
        cron(weekly_fleet_digest, weekday="mon", hour=7, minute=0),
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_tries = 5
    on_job_start = start_job_lock
    on_job_end = stop_job_lock
