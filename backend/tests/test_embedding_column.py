import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from app.config import settings
from app.embedding_column import match_embedding_column

_WIDTH = "SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'"


@pytest.mark.asyncio
async def test_a_changed_dimension_resizes_the_column_and_embeds_the_modules_again(db_session):
    """Everything in one transaction that is rolled back: the other tests need the
    configured width."""
    root = f"/tmp/embedding-column-{uuid.uuid4().hex[:8]}"
    for name, state, error in (
        ("done", "up_to_date", None),
        ("wrong_width", "failed", "DataError: expected 1536 dimensions, not 1024"),
        ("other_error", "failed", "timeout"),
        ("waiting", "pending", None),
    ):
        await db_session.execute(
            text(
                "INSERT INTO modules (repo_root, name, path, source_type, last_scanned_at, state, last_error) "
                "VALUES (:root, :name, '.', 'x', :now, :state, :error)"
            ),
            {"root": root, "name": name, "now": datetime.now(UTC), "state": state, "error": error},
        )
    await db_session.execute(
        text(
            "INSERT INTO chunks (module_id, chunk_type, content_hash, text, embedding) "
            "SELECT id, 'module', 'h', 't', :vector FROM modules WHERE repo_root = :root AND name = 'done'"
        ),
        {"root": root, "vector": str([0.5] * settings.embedding_dimensions)},
    )
    connection = await db_session.connection()

    await connection.run_sync(match_embedding_column, settings.embedding_dimensions)
    assert await db_session.scalar(text("SELECT count(*) FROM chunks WHERE content_hash = 'h'")) == 1

    await connection.run_sync(match_embedding_column, 8)
    assert await db_session.scalar(text(_WIDTH)) == "vector(8)"
    assert await db_session.scalar(text("SELECT count(*) FROM chunks")) == 0
    assert await db_session.scalar(text("SELECT to_regclass('ix_chunks_embedding_hnsw')")) is not None
    states = await db_session.execute(text("SELECT name, state FROM modules WHERE repo_root = :root"), {"root": root})
    assert dict(states.tuples().all()) == {
        "done": "embedding", "wrong_width": "embedding", "other_error": "failed", "waiting": "pending"
    }
    await db_session.rollback()
