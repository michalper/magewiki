from pathlib import Path

from app.scanner.composer_json import composer_completeness_findings, parse_composer_json


def test_parse_composer_json_with_array_license(demo_module_path: Path):
    result = parse_composer_json(demo_module_path / "composer.json")

    assert result.name == "vendor/module-sample"
    assert result.type == "magento2-module"
    assert result.license == ["MIT", "OSL-3.0"]
    assert result.description == "Sample fixture module for scanner tests"
    assert result.has_php_requirement is True
    assert result.php_constraint == ">=8.1"
    assert result.has_magento_dependency is True
    assert result.has_autoload_psr4 is True
    assert result.has_autoload_files is True
    assert result.has_phpunit_dev_dependency is False
    assert result.autoload_psr4 == {"Vendor\\Module\\": ""}
    assert result.scripts == []
    assert result.allow_plugins == {}


def test_parse_composer_json_missing_file(tmp_path: Path):
    assert parse_composer_json(tmp_path / "composer.json") is None


def test_parse_composer_json_returns_none_for_a_symlink(tmp_path: Path):
    """Security regression: a real symlink to a file outside the module
    root must never have its content read as composer.json."""
    outside = tmp_path.parent / "outside_composer.json"
    outside.write_text('{"name": "evil/evil"}', encoding="utf-8")
    link = tmp_path / "composer.json"
    link.symlink_to(outside)

    assert parse_composer_json(link) is None


def test_parse_composer_json_with_a_string_license(tmp_path: Path):
    (tmp_path / "composer.json").write_text('{"license": "MIT"}', encoding="utf-8")
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.license == ["MIT"]


def test_parse_composer_json_returns_none_for_malformed_json(tmp_path: Path):
    (tmp_path / "composer.json").write_text("{not valid json", encoding="utf-8")
    assert parse_composer_json(tmp_path / "composer.json") is None


def test_parse_composer_json_authors_skips_non_dict_entries_and_blank_names(tmp_path: Path):
    (tmp_path / "composer.json").write_text(
        '{"authors": ["not a dict", {"name": ""}, {"email": "no-name@example.com"}, '
        '{"name": "Real Author", "email": "real@example.com"}, {"name": "No Email Author"}]}',
        encoding="utf-8",
    )
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.authors == ["Real Author <real@example.com>", "No Email Author"]


def test_composer_completeness_findings_flags_only_whats_actually_missing(demo_module_path: Path):
    result = parse_composer_json(demo_module_path / "composer.json")
    findings = composer_completeness_findings(result)

    assert len(findings) == 1
    assert findings[0].check_type == "composer_completeness"
    assert findings[0].severity == "warning"
    assert "require-dev phpunit/phpunit" in findings[0].message


def test_composer_completeness_findings_flags_every_missing_field(tmp_path: Path):
    composer_json = tmp_path / "composer.json"
    composer_json.write_text("{}")
    result = parse_composer_json(composer_json)

    findings = composer_completeness_findings(result)

    assert {f.message for f in findings} == {
        "composer.json is missing name",
        "composer.json is missing description",
        "composer.json is missing type",
        "composer.json is missing license",
        "composer.json is missing require.php",
        "composer.json is missing a magento/* dependency in require",
        "composer.json is missing autoload.psr-4",
        "composer.json is missing autoload.files",
        "composer.json is missing require-dev phpunit/phpunit",
    }


def test_composer_completeness_findings_with_no_composer_json():
    assert composer_completeness_findings(None) == []


def test_parse_composer_json_scripts_returns_sorted_names_only(tmp_path: Path):
    (tmp_path / "composer.json").write_text(
        '{"scripts": {"post-install-cmd": "Foo\\\\Bar::install", "test": ["phpunit"]}}',
        encoding="utf-8",
    )
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.scripts == ["post-install-cmd", "test"]


def test_parse_composer_json_scripts_ignores_a_non_dict_value(tmp_path: Path):
    (tmp_path / "composer.json").write_text('{"scripts": "not an object"}', encoding="utf-8")
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.scripts == []


def test_parse_composer_json_autoload_psr4_normalizes_an_array_path_to_a_string(tmp_path: Path):
    (tmp_path / "composer.json").write_text(
        '{"autoload": {"psr-4": {"Vendor\\\\Module\\\\": ["src/", "generated/"]}}}',
        encoding="utf-8",
    )
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.autoload_psr4 == {"Vendor\\Module\\": "src/, generated/"}


def test_parse_composer_json_allow_plugins_keeps_only_boolean_values(tmp_path: Path):
    (tmp_path / "composer.json").write_text(
        '{"config": {"allow-plugins": {"dealerdirect/phpcodesniffer-composer-installer": true, '
        '"some/plugin": false, "weird/plugin": "not-a-bool"}}}',
        encoding="utf-8",
    )
    result = parse_composer_json(tmp_path / "composer.json")
    assert result.allow_plugins == {
        "dealerdirect/phpcodesniffer-composer-installer": True,
        "some/plugin": False,
    }


def test_parse_composer_json_declared_packages_cover_require_and_suggest(tmp_path: Path):
    (tmp_path / "composer.json").write_text(
        '{"require": {"php": ">=8.1", "ext-json": "*", "magento/module-sales": "*"},'
        ' "require-dev": {"phpunit/phpunit": "*"},'
        ' "suggest": {"magento/module-admin-notification": "for messages", "magento/module-sales": "dup"}}',
        encoding="utf-8",
    )
    result = parse_composer_json(tmp_path / "composer.json")
    assert result is not None
    assert result.declared_packages == ["magento/module-admin-notification", "magento/module-sales"]


def test_parse_composer_json_declared_packages_ignore_a_non_dict_suggest(tmp_path: Path):
    (tmp_path / "composer.json").write_text('{"suggest": ["magento/module-sales"]}', encoding="utf-8")
    result = parse_composer_json(tmp_path / "composer.json")
    assert result is not None
    assert result.declared_packages == []
