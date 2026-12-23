"""Do the stored facts match what is really in the scanned files?

The truth is counted here with nothing but the standard library, never with the
app's own parsers, so a file or element the scanner doesn't know about shows up
as a difference instead of as an empty, clean-looking result. That is how half
of all plugins and observers went missing unnoticed: every other fixture held
only the files the scanner already read.

composer-store has every shape Magento's own modules use. When a real shape turns
out to be missing, add it there first. With MAGEWIKI_MAGENTO_FIXTURE_PATH set,
the same comparison runs against a real Magento.
"""

import os
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select

from app.models import (
    AclResource,
    ConfigField,
    CronJob,
    DbTable,
    DiPlugin,
    DiPreference,
    DiVirtualType,
    EventObserver,
    Module,
    ModuleCacheType,
    ModuleEmailTemplate,
    ModuleExtensionAttribute,
    ModuleIndexer,
    ModuleMenuItem,
    ModuleMview,
    ModuleWidget,
    WebapiRoute,
)
from app.scanner.orchestrator import scan_repository
from tests.conftest import MAGENTO_FIXTURE_ENV, requires_magento_fixture

COMPOSER_STORE = Path(__file__).parent / "fixtures" / "composer-store"


def _elements(module_root: Path, globs: tuple[str, ...], xpath: str) -> Iterator[ET.Element]:
    for pattern in globs:
        for path in module_root.glob(pattern):
            yield from ET.parse(path).getroot().findall(xpath)  # noqa: S314 - local fixture files


def _count(*globs: str, xpath: str) -> Callable[[Path], int]:
    return lambda module_root: sum(1 for _ in _elements(module_root, globs, xpath))


# table -> how many of its facts a module's files really hold
_DI = ("etc/di.xml", "etc/*/di.xml")
TRUTH: dict[Any, Callable[[Path], int]] = {
    DiPreference: _count(*_DI, xpath="preference"),
    DiPlugin: lambda root: sum(1 for el in _elements(root, _DI, ".//type/plugin") if el.get("type")),
    DiVirtualType: lambda root: sum(1 for el in _elements(root, _DI, "virtualType") if el.get("type")),
    EventObserver: lambda root: sum(
        1 for el in _elements(root, ("etc/events.xml", "etc/*/events.xml"), "event/observer") if el.get("instance")
    ),
    # A <field> under <depends> names another field, it doesn't declare one.
    ConfigField: _count("etc/adminhtml/system.xml", "etc/adminhtml/system/**/*.xml", xpath=".//group/field"),
    CronJob: _count("etc/crontab.xml", xpath=".//job"),
    WebapiRoute: _count("etc/webapi.xml", xpath="route"),
    DbTable: _count("etc/db_schema.xml", xpath="table"),
    AclResource: _count("etc/acl.xml", xpath=".//resource"),
    ModuleIndexer: _count("etc/indexer.xml", xpath="indexer"),
    ModuleMview: _count("etc/mview.xml", xpath="view"),
    ModuleMenuItem: _count("etc/adminhtml/menu.xml", xpath=".//add"),
    ModuleWidget: _count("etc/widget.xml", xpath=".//widget"),
    ModuleCacheType: _count("etc/cache.xml", xpath="type"),
    ModuleEmailTemplate: _count("etc/email_templates.xml", xpath="template"),
    ModuleExtensionAttribute: _count("etc/extension_attributes.xml", xpath=".//attribute"),
}


async def _differences(db_session, repo_root: Path, truths: dict[Any, Callable[[Path], int]]) -> dict[str, str]:
    await scan_repository(str(repo_root), db_session)
    modules = (await db_session.scalars(select(Module).where(Module.repo_root == str(repo_root)))).all()
    assert modules
    differences = {}
    for model, truth in truths.items():
        stored = dict(
            (await db_session.execute(select(model.module_id, func.count()).group_by(model.module_id))).tuples().all()
        )
        for module in modules:
            expected = truth(repo_root / module.path)
            if stored.get(module.id, 0) != expected:
                differences[f"{module.name} {model.__tablename__}"] = f"{stored.get(module.id, 0)} of {expected}"
    return differences


@pytest.mark.asyncio
async def test_stored_facts_match_a_composer_style_store(db_session):
    # Guards the comparison itself: a fact the fixture doesn't have proves nothing.
    module_root = COMPOSER_STORE / "vendor" / "acme-corp" / "module-shapes.v2"
    assert [model.__tablename__ for model, truth in TRUTH.items() if truth(module_root) == 0] == []

    assert await _differences(db_session, COMPOSER_STORE.resolve(), TRUTH) == {}


@pytest.mark.asyncio
async def test_class_names_are_stored_without_a_leading_backslash(db_session):
    # composer-store's admin area writes them as \\Vendor\\Thing, as many modules do.
    await scan_repository(str(COMPOSER_STORE), db_session)

    for column in (
        DiPreference.for_type,
        DiPreference.preference_type,
        DiPlugin.intercepted_type,
        DiPlugin.plugin_class,
        DiVirtualType.name,
        DiVirtualType.virtual_type,
        EventObserver.observer_class,
    ):
        names = (await db_session.scalars(select(column))).all()
        assert names
        assert [name for name in names if name.startswith("\\")] == [], column


@requires_magento_fixture
@pytest.mark.asyncio
async def test_stored_facts_match_a_real_magento(db_session):
    # Several of Magento_Paypal's fields share one config path, which is stored once.
    truths = {model: truth for model, truth in TRUTH.items() if model is not ConfigField}
    assert await _differences(db_session, Path(os.environ[MAGENTO_FIXTURE_ENV]).resolve(), truths) == {}
