from app.scanner.undeclared_dependencies import (
    ClassDependencyRow,
    ModuleDeclarations,
    detect_undeclared_dependencies,
)


def _cls(module_id: int, fqcn: str, deps: list[str], file_path: str = "Model/X.php", line: int | None = 5):
    return ClassDependencyRow(module_id, fqcn, file_path, line, deps)


_PROVIDER = ModuleDeclarations("Vendor_Provider", "vendor/module-provider", ["php/whatever"], set())


def test_flags_a_dependency_declared_nowhere_once_per_missing_module_citing_the_first_use():
    classes = [
        _cls(1, "P\\Model\\Order", []),
        _cls(1, "P\\Model\\Item", []),
        _cls(2, "C\\Second", ["P\\Model\\Item"], file_path="Model/B.php"),
        _cls(2, "C\\First", ["Magento\\Framework\\Registry", "P\\Model\\OrderFactory"], file_path="Model/A.php"),
        _cls(2, "C\\Own", ["C\\First"], file_path="Model/C.php"),
    ]
    modules = {1: _PROVIDER, 2: ModuleDeclarations("Vendor_Consumer", "vendor/module-consumer", [], set())}

    findings = detect_undeclared_dependencies(classes, modules)

    assert len(findings) == 1
    module_id, finding = findings[0]
    assert module_id == 2
    assert finding.check_type == "undeclared_dependency"
    assert finding.severity == "warning"
    assert finding.file_path == "Model/A.php"
    assert finding.line == 5
    assert "`C\\First` takes `P\\Model\\OrderFactory` from Vendor_Provider" in finding.message


def test_a_module_xml_sequence_entry_declares_the_dependency():
    classes = [_cls(1, "P\\Order", []), _cls(2, "C\\A", ["P\\Order"])]
    modules = {1: _PROVIDER, 2: ModuleDeclarations("Vendor_Consumer", None, None, {"Vendor_Provider"})}
    assert detect_undeclared_dependencies(classes, modules) == []


def test_composer_require_or_suggest_declares_the_dependency():
    classes = [_cls(1, "P\\Order", []), _cls(2, "C\\A", ["P\\Order"])]
    modules = {1: _PROVIDER, 2: ModuleDeclarations("Vendor_Consumer", "c/c", ["vendor/module-provider"], set())}
    assert detect_undeclared_dependencies(classes, modules) == []


def test_without_composer_json_only_module_xml_can_declare_it():
    classes = [_cls(1, "P\\Order", []), _cls(2, "C\\A", ["P\\Order"], line=None)]
    modules = {1: _PROVIDER, 2: ModuleDeclarations("Vendor_Consumer", None, None, set())}
    [(module_id, finding)] = detect_undeclared_dependencies(classes, modules)
    assert module_id == 2
    assert finding.line is None


def test_a_provider_without_a_composer_name_can_only_be_declared_in_module_xml():
    classes = [_cls(1, "P\\Order", []), _cls(2, "C\\A", ["P\\Order"])]
    provider = ModuleDeclarations("Vendor_Provider", None, None, set())
    modules = {1: provider, 2: ModuleDeclarations("Vendor_Consumer", "c/c", ["vendor/module-provider"], set())}
    assert [m for m, _ in detect_undeclared_dependencies(classes, modules)] == [2]


def test_a_class_defined_in_two_modules_is_ambiguous_and_never_flagged():
    classes = [_cls(1, "P\\Dup", []), _cls(3, "P\\Dup", []), _cls(2, "C\\A", ["P\\Dup"])]
    modules = {
        1: _PROVIDER,
        2: ModuleDeclarations("Vendor_Consumer", None, None, set()),
        3: ModuleDeclarations("Vendor_Third", None, None, set()),
    }
    assert detect_undeclared_dependencies(classes, modules) == []


def test_modules_of_one_composer_package_need_no_declaration():
    classes = [_cls(1, "P\\A", []), _cls(2, "C\\B", ["P\\A"])]
    modules = {n: ModuleDeclarations(f"Acme_{n}", "acme/suite", [], set()) for n in (1, 2)}

    assert detect_undeclared_dependencies(classes, modules) == []
