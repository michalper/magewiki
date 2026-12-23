from arq import ArqRedis, create_pool
from arq.connections import RedisSettings

from app.config import settings

_pool: ArqRedis | None = None


async def get_arq_pool() -> ArqRedis:
    global _pool
    if _pool is None:
        _pool = await create_pool(RedisSettings.from_dsn(settings.redis_url))
    return _pool


def analyze_job_id(module_id: int, module_current_hash: str, relative_path: str, content_hash: str) -> str:
    """The id arq deduplicates analyze_file jobs by. The module's own hash is part
    of it because analyze_file exits early when that hash is out of date: without
    it, a file that is still queued when another file of its module changes would
    have its new job dropped as a duplicate of the old one, which then does nothing.
    """
    return f"analyze:{module_id}:{module_current_hash}:{relative_path}:{content_hash}"
