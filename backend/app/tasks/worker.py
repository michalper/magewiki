from typing import ClassVar

from arq import cron
from arq.connections import RedisSettings
from arq.cron import CronJob
from arq.typing import WorkerCoroutine
from arq.worker import Function, func

from app.config import settings
from app.tasks.jobs import (
    SCAN_RETRY_SECONDS,
    analyze_file,
    embed_chunks,
    nightly_scan_all,
    prune_module_history,
    refresh_magento_release_cache,
    scan_repository_job,
    synthesize_module,
    weekly_fleet_digest,
)

# arq stops a job after 5 minutes unless told otherwise. A scan with the PHP checks
# of a full Magento takes far longer: it was cut off with 31 of 223 modules saved.
# Not unlimited, because arq keeps the jobs of a killed worker locked for as long as
# the longest timeout.
SCAN_TIMEOUT_SECONDS = 4 * 60 * 60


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
        func(analyze_file, keep_result=0),
        func(synthesize_module, keep_result=0),
        func(embed_chunks, keep_result=0),
        func(
            scan_repository_job,
            timeout=SCAN_TIMEOUT_SECONDS,
            keep_result=0,
            # It retries while another scan of the same store is running.
            max_tries=SCAN_TIMEOUT_SECONDS // SCAN_RETRY_SECONDS,
        ),
    ]
    cron_jobs: ClassVar[list[CronJob]] = [
        cron(nightly_scan_all, hour=3, minute=0, timeout=SCAN_TIMEOUT_SECONDS),
        cron(refresh_magento_release_cache, hour=2, minute=30),
        cron(prune_module_history, hour=4, minute=0),
        cron(weekly_fleet_digest, weekday="mon", hour=7, minute=0),
    ]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_tries = 5
