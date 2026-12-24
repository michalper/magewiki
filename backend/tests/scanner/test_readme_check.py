from pathlib import Path

import pytest

from app.scanner.readme_check import has_readme


def test_has_readme_false_when_absent(demo_module_path: Path):
    assert has_readme(demo_module_path) is False


def test_has_readme_true_for_readme_md(tmp_path: Path):
    (tmp_path / "README.md").write_text("# A module\n")
    assert has_readme(tmp_path) is True


def test_has_readme_false_for_empty_file(tmp_path: Path):
    (tmp_path / "README.md").write_text("")
    assert has_readme(tmp_path) is False


def test_has_readme_true_for_readme_txt(tmp_path: Path):
    (tmp_path / "README.txt").write_text("A module.\n")
    assert has_readme(tmp_path) is True


@pytest.mark.parametrize("name", ["readme.md", "ReadMe.MD", "Readme.txt"])
def test_has_readme_in_any_letter_case(tmp_path: Path, monkeypatch, name: str):
    (tmp_path / name).write_text("Hello")
    # A Mac finds README.md here as well; the servers' file systems don't.
    monkeypatch.setattr(Path, "is_file", lambda path: path in path.parent.iterdir())
    assert has_readme(tmp_path)
