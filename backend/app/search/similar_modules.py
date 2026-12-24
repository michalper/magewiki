from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Same pgvector cosine-distance operator and CTE shape as hybrid.py's own
# semantic signal -- comparing two already-stored vectors directly, so
# (unlike hybrid_search) no query embedding needs to be computed/formatted
# as a string literal here.
#
# A module installed in several stores counts once, preferably as the copy from
# the same store as the module it is compared with.
_SIMILAR_SQL = text("""
WITH target AS (
    SELECT c.module_id, c.embedding, m.repo_root, COALESCE(m.composer_name, m.name) AS identity
    FROM chunks c
    JOIN modules m ON m.id = c.module_id
    WHERE c.module_id = :module_id AND c.chunk_type = 'module'
),
one_per_module AS (
    SELECT DISTINCT ON (COALESCE(m.composer_name, m.name))
           c.module_id, m.name, m.repo_root, m.composer_name,
           1 - (c.embedding <=> target.embedding) AS similarity
    FROM chunks c
    JOIN target ON true
    JOIN modules m ON m.id = c.module_id
    WHERE c.chunk_type = 'module'
      AND c.module_id != target.module_id
      AND COALESCE(m.composer_name, m.name) != target.identity
      AND 1 - (c.embedding <=> target.embedding) >= :min_similarity
    ORDER BY COALESCE(m.composer_name, m.name), m.repo_root = target.repo_root DESC, similarity DESC, c.module_id
)
SELECT * FROM one_per_module
ORDER BY similarity DESC, module_id
LIMIT :limit
""")


# Every module is compared with every other one, so the vectors are read and
# normalized once; a cosine of two normalized vectors is their inner product.
_DUPLICATE_PAIRS_SQL = text("""
WITH module_chunks AS MATERIALIZED (
    SELECT c.module_id, l2_normalize(c.embedding) AS embedding, m.name, m.composer_name, m.repo_root,
           COALESCE(m.composer_name, m.name) AS identity
    FROM chunks c
    JOIN modules m ON m.id = c.module_id
    WHERE c.chunk_type = 'module'
),
one_per_pair AS (
    SELECT DISTINCT ON (a.identity, b.identity)
           a.module_id AS a_id, a.name AS a_name, a.composer_name AS a_composer,
           b.module_id AS b_id, b.name AS b_name, b.composer_name AS b_composer,
           -(a.embedding <#> b.embedding) AS similarity
    FROM module_chunks a
    JOIN module_chunks b ON a.identity < b.identity
    WHERE -(a.embedding <#> b.embedding) >= :min_similarity
    ORDER BY a.identity, b.identity, a.repo_root = b.repo_root DESC, similarity DESC, a.module_id, b.module_id
)
SELECT * FROM one_per_pair
ORDER BY similarity DESC, a_id, b_id
LIMIT :limit
""")


@dataclass
class SimilarModule:
    module_id: int
    name: str
    repo_root: str
    composer_name: str | None
    similarity: float


@dataclass
class DuplicateModulePair:
    module_a_id: int
    module_a_name: str
    module_a_composer_name: str | None
    module_b_id: int
    module_b_name: str
    module_b_composer_name: str | None
    similarity: float


# Changes whenever a module's description, name or store does.
_MODULE_CHUNKS_VERSION_SQL = text("""
SELECT md5(string_agg(concat_ws('|', c.id, c.content_hash, m.id, m.name, m.composer_name, m.repo_root), ',' ORDER BY c.id))
FROM chunks c
JOIN modules m ON m.id = c.module_id
WHERE c.chunk_type = 'module'
""")

# The answers for the current version only: (min_similarity, limit) -> pairs.
_duplicate_pairs_cache: dict[tuple[float, int], list[DuplicateModulePair]] = {}
_duplicate_pairs_cache_version: str | None = None


async def find_similar_modules(
    session: AsyncSession, module_id: int, limit: int = 10, min_similarity: float = 0.5
) -> list[SimilarModule]:
    """The most semantically similar other modules to `module_id`, by cosine
    similarity over Phase 4's existing module-level embeddings (chunks.chunk_type
    == 'module', exactly one row per analyzed module, see app/tasks/jobs.py's
    embed_chunks) -- no new scan, no new embedding API call. `min_similarity`
    is a judgment-call default (same spirit as LICENSE_RISK_PREFIXES: this
    project's own opinion on "similar enough to be worth surfacing," not a
    universal threshold), not something fetched from settings.

    Fleet-wide, not scoped to one repo_root -- unlike cross-module conflict
    detection (which must stay per-store, matching Magento's own per-store
    declarative-merge semantics), "do we have two modules doing the same
    third-party integration" is a genuinely cross-repo question.

    Returns [] if `module_id` has no 'module' chunk yet (not analyzed/
    embedded) -- the `target` CTE comes back empty, so the `JOIN target ON
    true` yields zero rows; same "doesn't exist yet" handling
    hybrid.py/evaluation/faithfulness.py already use for this table.

    The min_similarity cutoff and the same-vendor/package exclusion are
    both pushed into the query's WHERE clause, so `LIMIT :limit` is exact
    -- no Python-side filtering or over-fetch guess needed.
    """
    rows = (
        await session.execute(
            _SIMILAR_SQL, {"module_id": module_id, "limit": limit, "min_similarity": min_similarity}
        )
    ).all()
    return [
        SimilarModule(
            module_id=row.module_id,
            name=row.name,
            repo_root=row.repo_root,
            composer_name=row.composer_name,
            similarity=row.similarity,
        )
        for row in rows
    ]


async def find_duplicate_module_pairs(
    session: AsyncSession, min_similarity: float = 0.5, limit: int = 50
) -> list[DuplicateModulePair]:
    """Every pair of modules fleet-wide whose module-level embeddings are
    close but aren't the same vendor/package -- the same relationship
    find_similar_modules surfaces one module at a time, computed for the
    whole fleet at once (e.g. for a "possible duplicates" overview).
    `a.identity < b.identity` in the self-join rules out self-pairs, copies
    of one module and mirrored duplicates (A,B and B,A). Like find_similar_modules, the
    min_similarity cutoff and the same-vendor/package exclusion are both
    in the query's WHERE clause, so `LIMIT :limit` is exact.

    Takes seconds for a fleet of 1,500 modules, so the answer is kept in memory
    until a module description changes.
    """
    global _duplicate_pairs_cache_version
    version = await session.scalar(_MODULE_CHUNKS_VERSION_SQL)
    if version != _duplicate_pairs_cache_version:
        _duplicate_pairs_cache.clear()
        _duplicate_pairs_cache_version = version
    if (cached := _duplicate_pairs_cache.get((min_similarity, limit))) is not None:
        return cached

    rows = (
        await session.execute(_DUPLICATE_PAIRS_SQL, {"limit": limit, "min_similarity": min_similarity})
    ).all()
    pairs = [
        DuplicateModulePair(
            module_a_id=row.a_id,
            module_a_name=row.a_name,
            module_a_composer_name=row.a_composer,
            module_b_id=row.b_id,
            module_b_name=row.b_name,
            module_b_composer_name=row.b_composer,
            similarity=row.similarity,
        )
        for row in rows
    ]
    # Another request may have seen a newer version while this one was waiting.
    if version == _duplicate_pairs_cache_version:
        _duplicate_pairs_cache[(min_similarity, limit)] = pairs
    return pairs
