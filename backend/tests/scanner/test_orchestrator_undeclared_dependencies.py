from pathlib import Path

import pytest
from sqlalchemy import select

from app.models import Module, ModuleQualityFinding, PhpClass
from app.scanner.orchestrator import scan_repository, scan_repository_events
from app.search.code_dependencies import find_direct_code_dependents


def _write_module(repo_root: Path, short: str, php: str, sequence: str = "", composer: str | None = None) -> Path:
    module_dir = repo_root / "app" / "code" / "Vendor" / short
    (module_dir / "etc").mkdir(parents=True, exist_ok=True)
    (module_dir / "Model").mkdir(exist_ok=True)
    (module_dir / "etc" / "module.xml").write_text(
        f'<?xml version="1.0"?><config><module name="Vendor_{short}"><sequence>{sequence}</sequence></module></config>',
        encoding="utf-8",
    )
    (module_dir / "Model" / "Thing.php").write_text(php, encoding="utf-8")
    if composer is not None:
        (module_dir / "composer.json").write_text(composer, encoding="utf-8")
    return module_dir


async def _scan(repo_root: Path, db_session) -> None:
    async for _event in scan_repository_events(str(repo_root), db_session):
        pass


async def _findings(db_session, repo_root: Path) -> list[tuple[str, str | None]]:
    return [
        (name, path)
        for name, path in (
            await db_session.execute(
                select(Module.name, ModuleQualityFinding.file_path)
                .join(ModuleQualityFinding, ModuleQualityFinding.module_id == Module.id)
                .where(
                    Module.repo_root == str(repo_root),
                    ModuleQualityFinding.check_type == "undeclared_dependency",
                )
            )
        ).all()
    ]


@pytest.mark.asyncio
async def test_scan_stores_constructor_dependencies_flags_an_undeclared_one_and_clears_it_on_rescan(
    tmp_path: Path, db_session
):
    repo_root = tmp_path / "repo"
    _write_module(
        repo_root,
        "Provider",
        "<?php\nnamespace Vendor\\Provider\\Model;\nclass Thing {}\n",
        composer='{"name": "vendor/module-provider"}',
    )
    consumer_php = (
        "<?php\nnamespace Vendor\\Consumer\\Model;\n"
        "use Vendor\\Provider\\Model\\Thing as ProviderThing;\n"
        "class Thing { public function __construct(ProviderThing $thing) {} }\n"
    )
    _write_module(repo_root, "Consumer", consumer_php, composer='{"name": "vendor/module-consumer"}')

    await _scan(repo_root, db_session)

    stored = await db_session.scalar(select(PhpClass.constructor_dependencies).where(PhpClass.fqcn == "Vendor\\Consumer\\Model\\Thing"))
    assert stored == ["Vendor\\Provider\\Model\\Thing"]
    consumer = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_Consumer")
    )
    assert consumer.composer_declared_packages == []
    assert await _findings(db_session, repo_root) == [("Vendor_Consumer", "Model/Thing.php")]

    # Declaring it in composer.json "suggest" clears the finding on the next scan.
    _write_module(
        repo_root,
        "Consumer",
        consumer_php,
        composer='{"name": "vendor/module-consumer", "suggest": {"vendor/module-provider": "optional"}}',
    )
    await _scan(repo_root, db_session)
    assert await _findings(db_session, repo_root) == []


@pytest.mark.asyncio
async def test_a_module_without_composer_json_declares_through_module_xml(tmp_path: Path, db_session):
    repo_root = tmp_path / "repo"
    _write_module(repo_root, "Provider", "<?php\nnamespace Vendor\\Provider\\Model;\nclass Thing {}\n")
    _write_module(
        repo_root,
        "Consumer",
        "<?php\nnamespace Vendor\\Consumer\\Model;\n"
        "class Thing { public function __construct(\\Vendor\\Provider\\Model\\Thing $t) {} }\n",
        sequence='<module name="Vendor_Provider"/>',
    )

    await _scan(repo_root, db_session)

    consumer = await db_session.scalar(
        select(Module).where(Module.repo_root == str(repo_root), Module.name == "Vendor_Consumer")
    )
    assert consumer.composer_declared_packages is None
    assert await _findings(db_session, repo_root) == []


@pytest.mark.asyncio
async def test_stand_ins_in_a_modules_tests_dont_make_it_the_owner_of_a_class(tmp_path, db_session):
    def write(module: str, path: str, php: str) -> None:
        file = tmp_path / "app" / "code" / "Vendor" / module / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"<?php\n{php}")

    for name in ("Owner", "User", "Marketing"):
        write(name, "registration.php", "")
        (tmp_path / "app" / "code" / "Vendor" / name / "etc").mkdir()
        (tmp_path / "app" / "code" / "Vendor" / name / "etc" / "module.xml").write_text(
            f'<config><module name="Vendor_{name}"/></config>'
        )
    thing = "namespace Vendor\\Owner; class Thing {}"
    write("Owner", "Thing.php", thing)
    write("User", "Model/Uses.php", "namespace Vendor\\User; class Uses { function __construct(\\Vendor\\Owner\\Thing $t) {} }")
    write("Marketing", "Test/Unit/_stubs/Thing.php", thing)
    write("Marketing", "Test/Unit/Fake.php", "namespace Vendor\\Marketing; class Fake { function __construct(\\Vendor\\User\\Uses $u) {} }")
    await scan_repository(str(tmp_path), db_session)

    modules = {m.name: m for m in await db_session.scalars(select(Module).where(Module.repo_root == str(tmp_path)))}
    findings = await db_session.execute(
        select(ModuleQualityFinding.module_id, ModuleQualityFinding.message).where(
            ModuleQualityFinding.module_id.in_([m.id for m in modules.values()]),
            ModuleQualityFinding.check_type == "undeclared_dependency",
        )
    )
    found = [(module_id, "Vendor_Owner" in message) for module_id, message in findings]
    assert found == [(modules["Vendor_User"].id, True)]
    dependents = {name: await find_direct_code_dependents(db_session, m) for name, m in modules.items()}
    assert {name: [d.module_name for d in found] for name, found in dependents.items()} == {
        "Vendor_Owner": ["Vendor_User"],
        "Vendor_User": [],
        "Vendor_Marketing": [],
    }
