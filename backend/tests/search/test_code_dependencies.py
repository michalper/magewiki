import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete

from app.models import Module, PhpClass
from app.search.code_dependencies import build_class_owners, find_direct_code_dependents, owner_of


def test_owner_of_maps_generated_factory_and_proxy_classes_to_the_base_class_module():
    owners = {"V\\A\\Model\\Thing": 1, "V\\Shared": None}
    assert owner_of("V\\A\\Model\\Thing", owners) == 1
    assert owner_of("V\\A\\Model\\ThingFactory", owners) == 1
    assert owner_of("V\\A\\Model\\Thing\\Proxy", owners) == 1
    assert owner_of("V\\Shared", owners) is None
    assert owner_of("Magento\\Framework\\Registry", owners) is None
    assert owner_of("Magento\\Framework\\RegistryFactory", owners) is None


def test_build_class_owners_marks_a_class_defined_in_two_modules_ambiguous():
    owners = build_class_owners([("V\\A", 1), ("V\\B", 2), ("V\\Dup", 1), ("V\\Dup", 2), ("V\\A", 1)])
    assert owners == {"V\\A": 1, "V\\B": 2, "V\\Dup": None}


async def _make_module(session, name: str, repo_root: str) -> Module:
    module = Module(
        repo_root=repo_root,
        name=name,
        path=name,
        source_type="app_code",
        state="up_to_date",
        current_hash=f"hash-{name}",
        last_scanned_at=datetime.now(UTC),
    )
    session.add(module)
    await session.flush()
    return module


def _php_class(module: Module, fqcn: str, dependencies: list[str] | None = None) -> PhpClass:
    return PhpClass(
        module_id=module.id,
        fqcn=fqcn,
        class_name=fqcn.rsplit("\\", 1)[-1],
        kind="class",
        file_path=fqcn.rsplit("\\", 1)[-1] + ".php",
        constructor_dependencies=dependencies or [],
    )


@pytest.mark.asyncio
async def test_find_direct_code_dependents_one_hop_per_module_in_the_same_store(db_session):
    suffix = uuid.uuid4().hex[:8]
    root = f"/tmp/code-deps-test-{suffix}"
    target = await _make_module(db_session, f"Vendor_Target{suffix}", root)
    user = await _make_module(db_session, f"Vendor_User{suffix}", root)
    via_factory = await _make_module(db_session, f"Vendor_Factory{suffix}", root)
    fake_factory = await _make_module(db_session, f"Vendor_FakeFactory{suffix}", root)
    other_store = await _make_module(db_session, f"Vendor_User{suffix}", root + "-other")
    db_session.add_all(
        [
            _php_class(target, "T\\Model\\Order"),
            _php_class(target, "T\\Model\\Self", ["T\\Model\\Order"]),  # its own module: not a dependent
            _php_class(user, "U\\A", ["Magento\\Framework\\Registry", "T\\Model\\Order"]),
            _php_class(user, "U\\B", ["T\\Model\\Order"]),  # second class of the same module: listed once
            _php_class(via_factory, "F\\A", ["T\\Model\\Order\\Proxy"]),
            # A real, hand-written T\Model\OrderFactory class defined in another
            # module: overlaps the target's generated-name list, but depends on
            # that module, not on the target.
            _php_class(fake_factory, "T\\Model\\OrderFactory"),
            _php_class(fake_factory, "X\\UsesRealFactory", ["T\\Model\\OrderFactory"]),
            _php_class(other_store, "U\\A", ["T\\Model\\Order"]),
        ]
    )
    await db_session.commit()

    try:
        dependents = await find_direct_code_dependents(db_session, target)
    finally:
        await db_session.execute(
            delete(Module).where(Module.id.in_([target.id, user.id, via_factory.id, fake_factory.id, other_store.id]))
        )
        await db_session.commit()

    assert [(d.module_name, d.example_class, d.example_file, d.uses_class) for d in dependents] == [
        (via_factory.name, "F\\A", "A.php", "T\\Model\\Order\\Proxy"),
        (user.name, "U\\A", "A.php", "T\\Model\\Order"),
    ]


@pytest.mark.asyncio
async def test_find_direct_code_dependents_is_empty_for_a_module_without_classes(db_session):
    suffix = uuid.uuid4().hex[:8]
    lonely = await _make_module(db_session, f"Vendor_Lonely{suffix}", f"/tmp/code-deps-test-{suffix}")
    await db_session.commit()
    try:
        assert await find_direct_code_dependents(db_session, lonely) == []
    finally:
        await db_session.execute(delete(Module).where(Module.id == lonely.id))
        await db_session.commit()
