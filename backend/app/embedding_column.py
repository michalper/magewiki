from sqlalchemy import Connection, text


def match_embedding_column(connection: Connection, dimensions: int) -> None:
    """Give chunks.embedding the width of EMBEDDING_DIMENSIONS. Runs at the end of
    every `alembic upgrade head` (alembic/env.py), i.e. on every `make up`: a
    migration runs only once, so a setting changed later never reached the column.

    Vectors of another width are useless to the new model, so the chunks go and
    their modules wait for new ones, which the worker picks up by itself
    (resume_stranded_modules). The old vectors stay in analysis_cache, so going
    back costs nothing.
    """
    current = connection.scalar(
        text("SELECT atttypmod FROM pg_attribute WHERE attrelid = 'chunks'::regclass AND attname = 'embedding'")
    )
    if current == dimensions:
        return
    print(f"EMBEDDING_DIMENSIONS changed from {current} to {dimensions}: every analyzed module is embedded again")
    connection.execute(text("DROP INDEX ix_chunks_embedding_hnsw"))
    connection.execute(text("TRUNCATE chunks"))
    connection.execute(text(f"ALTER TABLE chunks ALTER COLUMN embedding TYPE vector({int(dimensions)})"))
    connection.execute(
        text("CREATE INDEX ix_chunks_embedding_hnsw ON chunks USING hnsw (embedding vector_cosine_ops)")
    )
    # Also the modules that failed because the width didn't match.
    connection.execute(
        text(
            "UPDATE modules SET state = 'embedding', retry_count = 0, last_error = NULL "
            "WHERE state = 'up_to_date' OR (state = 'failed' AND last_error LIKE '%expected % dimensions, not %')"
        )
    )
