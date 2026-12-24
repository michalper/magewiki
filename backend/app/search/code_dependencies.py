from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Module, PhpClass

# Classes Magento generates at runtime for any class X: XFactory creates new
# X instances and X\Proxy defers loading X. Neither exists in any module's
# source, so a constructor typed with one really depends on X's module.
_GENERATED_SUFFIXES = ("Factory", "\\Proxy")


# Tests may bring their own stand-ins for classes of other modules (Klaviyo's Test/
# has 78 for Magento core), so a class there neither belongs to the module nor
# makes it depend on anything. Only at the module's root: Controller/Adminhtml/Test/
# is ordinary code.
NOT_TEST_CODE = PhpClass.file_path.op("!~*")(r"^(dev/)?tests?/")


def generated_variants(fqcn: str) -> list[str]:
    return [fqcn + suffix for suffix in _GENERATED_SUFFIXES]


def owner_of(dependency: str, owners: dict[str, int | None]) -> int | None:
    """The module id defining `dependency` (or the class it is a generated
    Factory/Proxy for), or None when no scanned module defines it -- e.g.
    Magento\\Framework, a library rather than a module -- or when more than one
    does, which is ambiguous and not guessed.
    """
    if dependency in owners:
        return owners[dependency]
    for suffix in _GENERATED_SUFFIXES:
        if dependency.endswith(suffix):
            return owners.get(dependency[: -len(suffix)])
    return None


def build_class_owners(rows: list[tuple[str, int]]) -> dict[str, int | None]:
    """(fqcn, module_id) pairs -> fqcn -> owning module id, None when 2+ modules
    define the same class name."""
    owners: dict[str, int | None] = {}
    for fqcn, module_id in rows:
        owners[fqcn] = module_id if owners.get(fqcn, module_id) == module_id else None
    return owners


async def load_class_owners(session: AsyncSession, repo_root: str) -> dict[str, int | None]:
    rows = (
        await session.execute(
            select(PhpClass.fqcn, PhpClass.module_id)
            .join(Module, Module.id == PhpClass.module_id)
            .where(Module.repo_root == repo_root, NOT_TEST_CODE)
        )
    ).all()
    return build_class_owners([(fqcn, module_id) for fqcn, module_id in rows])


@dataclass
class CodeDependent:
    module_id: int
    module_name: str
    example_class: str
    example_file: str
    uses_class: str


async def find_direct_code_dependents(session: AsyncSession, module: Module) -> list[CodeDependent]:
    """Other modules in the same store whose classes take a class of `module`
    in their constructor -- one hop only. Not walked transitively on purpose:
    measured on the public Magento core, constructor links form one big cycle,
    and a transitive walk reports every one of its 190 modules as broken by
    removing any module at all, which answers nothing.
    """
    owners = await load_class_owners(session, module.repo_root)
    own = [fqcn for fqcn, owner in owners.items() if owner == module.id]
    if not own:
        return []
    targets = own + [variant for fqcn in own for variant in generated_variants(fqcn)]

    rows = (
        await session.execute(
            select(PhpClass.module_id, Module.name, PhpClass.fqcn, PhpClass.file_path, PhpClass.constructor_dependencies)
            .join(Module, Module.id == PhpClass.module_id)
            .where(
                Module.repo_root == module.repo_root,
                PhpClass.module_id != module.id,
                NOT_TEST_CODE,
                PhpClass.constructor_dependencies.overlap(targets),
            )
            .order_by(Module.name, PhpClass.fqcn)
        )
    ).all()

    dependents: dict[int, CodeDependent] = {}
    for module_id, module_name, fqcn, file_path, dependencies in rows:
        if module_id in dependents:
            continue
        # A row can overlap `targets` only through a generated-looking name
        # that another module really defines (a hand-written XFactory class),
        # which then isn't a dependency on `module` at all.
        uses_class = next((d for d in dependencies if owner_of(d, owners) == module.id), None)
        if uses_class is not None:
            dependents[module_id] = CodeDependent(module_id, module_name, fqcn, file_path, uses_class)
    return list(dependents.values())
