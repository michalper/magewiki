import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.models import Chunk, Module
from app.search.similar_modules import find_duplicate_module_pairs, find_similar_modules


def _vector(active: dict[int, float]) -> list[float]:
    v = [0.0] * 1536
    for i, val in active.items():
        v[i] = val
    return v


def _base_dim(suffix: str) -> int:
    """A per-test pseudo-random dimension index, derived from the test's own
    uuid suffix. find_similar_modules is deliberately fleet-wide (see its
    own docstring), and this project's db_session fixture (tests/conftest.py)
    never rolls back between tests -- every committed Chunk row from every
    earlier test in this file (and this whole pytest run) is still real,
    queryable data. A fixed dimension like 0 would make every test's
    "identical vector" collide with every other test's, exactly like two
    real near-duplicate modules -- basing each test's own vectors on its own
    random suffix keeps different tests' clusters orthogonal to each other.
    """
    return int(suffix, 16) % 1500


async def _make_module(session, suffix: str, name: str | None = None, composer_name: str | None = None) -> Module:
    module = Module(
        repo_root=f"/tmp/similar-modules-test-{suffix}",
        name=name or f"SimilarTestModule_{suffix}",
        composer_name=composer_name,
        path=".",
        source_type="standalone",
        state="up_to_date",
        current_hash=f"hash-{suffix}",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


async def _add_module_chunk(session, module: Module, embedding: list[float]) -> None:
    session.add(
        Chunk(
            module_id=module.id,
            chunk_type="module",
            content_hash=f"module-chunk-{module.id}",
            text=f"module summary for {module.name}",
            embedding=embedding,
        )
    )


@pytest.mark.asyncio
async def test_returns_empty_when_target_module_has_no_module_chunk(db_session):
    suffix = uuid.uuid4().hex[:8]
    module = await _make_module(db_session, suffix)
    await db_session.commit()

    assert await find_similar_modules(db_session, module.id) == []


@pytest.mark.asyncio
async def test_orders_by_cosine_similarity_and_applies_the_threshold(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    target = await _make_module(db_session, f"{suffix}-target")
    close = await _make_module(db_session, f"{suffix}-close")
    far = await _make_module(db_session, f"{suffix}-far")

    await _add_module_chunk(db_session, target, _vector({base: 1.0}))
    await _add_module_chunk(db_session, close, _vector({base: 0.99, base + 1: 0.01}))  # nearly identical
    await _add_module_chunk(db_session, far, _vector({base + 1: 1.0}))  # orthogonal -- below threshold
    await db_session.commit()

    results = await find_similar_modules(db_session, target.id, min_similarity=0.5)

    assert [r.module_id for r in results] == [close.id]
    assert results[0].similarity > 0.9


@pytest.mark.asyncio
async def test_excludes_a_match_with_the_same_composer_name(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    target = await _make_module(db_session, f"{suffix}-target", composer_name="vendor/shared-package")
    same_package = await _make_module(
        db_session, f"{suffix}-same-package", composer_name="vendor/shared-package"
    )
    different_package = await _make_module(
        db_session, f"{suffix}-different-package", composer_name="vendor/other-package"
    )

    identical_vector = _vector({base: 1.0})
    await _add_module_chunk(db_session, target, identical_vector)
    await _add_module_chunk(db_session, same_package, identical_vector)
    await _add_module_chunk(db_session, different_package, identical_vector)
    await db_session.commit()

    results = await find_similar_modules(db_session, target.id, min_similarity=0.5)

    assert [r.module_id for r in results] == [different_package.id]


@pytest.mark.asyncio
async def test_falls_back_to_name_when_composer_name_is_null_for_the_exclusion(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    # Same literal name for both, but still each module's own unique suffix
    # in the *repo_root* (via _make_module) so they're still distinguishable
    # rows -- only `name` collides, which is the thing under test.
    name = f"Vendor_SamePackage_{suffix}"
    target = await _make_module(db_session, f"{suffix}-target", name=name, composer_name=None)
    same_name = await _make_module(db_session, f"{suffix}-dup", name=name, composer_name=None)

    identical_vector = _vector({base: 1.0})
    await _add_module_chunk(db_session, target, identical_vector)
    await _add_module_chunk(db_session, same_name, identical_vector)
    await db_session.commit()

    results = await find_similar_modules(db_session, target.id, min_similarity=0.5)

    assert results == []


@pytest.mark.asyncio
async def test_respects_the_limit(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    target = await _make_module(db_session, f"{suffix}-target")
    await _add_module_chunk(db_session, target, _vector({base: 1.0}))

    others = []
    for i in range(5):
        other = await _make_module(db_session, f"{suffix}-other-{i}")
        await _add_module_chunk(db_session, other, _vector({base: 0.99, base + 1 + i: 0.01}))
        others.append(other)
    await db_session.commit()

    results = await find_similar_modules(db_session, target.id, limit=3, min_similarity=0.5)

    assert len(results) == 3


@pytest.mark.asyncio
async def test_duplicate_pairs_finds_a_real_pair_above_threshold(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    a = await _make_module(db_session, f"{suffix}-a")
    b = await _make_module(db_session, f"{suffix}-b")

    await _add_module_chunk(db_session, a, _vector({base: 1.0}))
    await _add_module_chunk(db_session, b, _vector({base: 0.99, base + 1: 0.01}))
    await db_session.commit()

    # limit=10_000: this check is fleet-wide and db_session never rolls back
    # between tests (see _base_dim's own comment above), so every earlier
    # test's committed pairs are still real, queryable rows -- a high
    # explicit limit keeps this test's own pair from being crowded out of
    # the ranking as the pytest run accumulates more of them, instead of
    # relying on the default limit=50 staying bigger than that count forever.
    results = await find_duplicate_module_pairs(db_session, min_similarity=0.5, limit=10_000)

    pair = next(p for p in results if {p.module_a_id, p.module_b_id} == {a.id, b.id})
    assert pair.similarity > 0.9


@pytest.mark.asyncio
async def test_duplicate_pairs_excludes_same_vendor_package(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    a = await _make_module(db_session, f"{suffix}-a", composer_name="vendor/shared-package")
    b = await _make_module(db_session, f"{suffix}-b", composer_name="vendor/shared-package")

    identical_vector = _vector({base: 1.0})
    await _add_module_chunk(db_session, a, identical_vector)
    await _add_module_chunk(db_session, b, identical_vector)
    await db_session.commit()

    results = await find_duplicate_module_pairs(db_session, min_similarity=0.5, limit=10_000)

    assert not any({p.module_a_id, p.module_b_id} == {a.id, b.id} for p in results)


@pytest.mark.asyncio
async def test_duplicate_pairs_drops_below_threshold_pairs(db_session):
    suffix = uuid.uuid4().hex[:8]
    base = _base_dim(suffix)
    a = await _make_module(db_session, f"{suffix}-a")
    b = await _make_module(db_session, f"{suffix}-b")

    await _add_module_chunk(db_session, a, _vector({base: 1.0}))
    await _add_module_chunk(db_session, b, _vector({base + 1: 1.0}))  # orthogonal
    await db_session.commit()

    results = await find_duplicate_module_pairs(db_session, min_similarity=0.5)

    assert not any({p.module_a_id, p.module_b_id} == {a.id, b.id} for p in results)


@pytest_asyncio.fixture
async def copies(db_session):
    """The modules "Target" and "Other" in store "a" and store "b", all with the same embedding."""
    suffix = uuid.uuid4().hex[:8]
    embedding = _vector({_base_dim(suffix): 1.0})
    ids = {}
    for store in ("a", "b"):
        for name in ("Target", "Other"):
            module = await _make_module(db_session, f"{suffix}-{store}", name=f"{name}_{suffix}")
            await _add_module_chunk(db_session, module, embedding)
            ids[name, store] = module.id
    await db_session.commit()
    yield ids
    await db_session.execute(delete(Module).where(Module.id.in_(ids.values())))
    await db_session.commit()


@pytest.mark.asyncio
async def test_a_module_in_two_stores_is_listed_once_as_the_copy_from_the_same_store(db_session, copies):
    for store in ("a", "b"):
        results = await find_similar_modules(db_session, copies["Target", store], min_similarity=0.99)
        assert [r.module_id for r in results if r.module_id in copies.values()] == [copies["Other", store]]


@pytest.mark.asyncio
async def test_duplicate_pairs_lists_a_pair_present_in_two_stores_once(db_session, copies):
    pairs = await find_duplicate_module_pairs(db_session, min_similarity=0.99, limit=1000)

    mine = [(p.module_a_id, p.module_b_id) for p in pairs if p.module_a_id in copies.values()]
    assert len(mine) == 1
    assert mine[0] in {(copies["Other", store], copies["Target", store]) for store in ("a", "b")}


@pytest.mark.asyncio
async def test_duplicate_pairs_are_computed_again_only_after_a_module_changes(db_session):
    suffix = uuid.uuid4().hex[:8]
    dim = _base_dim(suffix)
    a = await _make_module(db_session, f"{suffix}-a", name=f"CacheA_{suffix}")
    b = await _make_module(db_session, f"{suffix}-b", name=f"CacheB_{suffix}")
    await _add_module_chunk(db_session, a, _vector({dim: 1.0}))
    await _add_module_chunk(db_session, b, _vector({dim: 3.0, dim + 1: 4.0}))
    await db_session.commit()

    def of_a(pairs):
        return [(p.module_b_name, round(p.similarity, 5)) for p in pairs if p.module_a_id == a.id]

    first = await find_duplicate_module_pairs(db_session, min_similarity=0.55, limit=200)
    assert of_a(first) == [(b.name, 0.6)]
    assert await find_duplicate_module_pairs(db_session, min_similarity=0.55, limit=200) is first
    assert of_a(await find_duplicate_module_pairs(db_session, min_similarity=0.65, limit=200)) == []

    b.name = f"CacheRenamed_{suffix}"
    await db_session.commit()
    renamed = await find_duplicate_module_pairs(db_session, min_similarity=0.55, limit=200)
    assert of_a(renamed) == [(b.name, 0.6)]

    await db_session.delete(b)
    await db_session.commit()
    assert of_a(await find_duplicate_module_pairs(db_session, min_similarity=0.55, limit=200)) == []
