from dataclasses import dataclass

from app.scanner.dto import QualityFinding
from app.search.code_dependencies import build_class_owners, owner_of


@dataclass
class ClassDependencyRow:
    module_id: int
    fqcn: str
    file_path: str
    start_line: int | None
    constructor_dependencies: list[str]


@dataclass
class ModuleDeclarations:
    name: str
    composer_name: str | None
    # None when the module has no composer.json at all: then module.xml is
    # the only place it can declare a dependency.
    composer_declared_packages: list[str] | None
    sequence: set[str]


def detect_undeclared_dependencies(
    classes: list[ClassDependencyRow], modules: dict[int, ModuleDeclarations]
) -> list[tuple[int, QualityFinding]]:
    """A module whose class takes another module's class in its constructor,
    without declaring that module anywhere: not in module.xml <sequence>, not
    in composer.json "require", and not in "suggest" (an optional dependency,
    used by Magento core itself for exactly this). Such a module breaks when it
    is installed or deployed without the other one. One finding per
    (module, missing module), citing the first class that uses it. 0 on a
    clean Magento core.
    """
    owners = build_class_owners([(c.fqcn, c.module_id) for c in classes])

    first_use: dict[tuple[int, int], tuple[ClassDependencyRow, str]] = {}
    for cls in sorted(classes, key=lambda c: (c.file_path, c.start_line or 0)):
        declarations = modules[cls.module_id]
        for dependency in cls.constructor_dependencies:
            owner = owner_of(dependency, owners)
            if owner is None or owner == cls.module_id or (cls.module_id, owner) in first_use:
                continue
            owner_info = modules[owner]
            if owner_info.name in declarations.sequence:
                continue
            if owner_info.composer_name is not None and owner_info.composer_name == declarations.composer_name:
                continue  # two modules of one package are always installed together
            if (
                declarations.composer_declared_packages is not None
                and owner_info.composer_name is not None
                and owner_info.composer_name in declarations.composer_declared_packages
            ):
                continue
            first_use[(cls.module_id, owner)] = (cls, dependency)

    findings: list[tuple[int, QualityFinding]] = []
    for (module_id, owner), (cls, dependency) in sorted(first_use.items()):
        owner_name = modules[owner].name
        findings.append(
            (
                module_id,
                QualityFinding(
                    check_type="undeclared_dependency",
                    severity="warning",
                    file_path=cls.file_path,
                    line=cls.start_line,
                    message=(
                        f"`{cls.fqcn}` takes `{dependency}` from {owner_name} in its constructor, but this module "
                        f"doesn't declare {owner_name} in module.xml or composer.json (require or suggest) — "
                        "installing or deploying it without that module breaks."
                    ),
                ),
            )
        )
    return findings
