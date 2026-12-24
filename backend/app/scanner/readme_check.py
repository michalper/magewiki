from pathlib import Path

_README_NAMES = {"readme.md", "readme.txt"}


def has_readme(module_root: Path) -> bool:
    """In any letter case: GitHub shows a readme.md too."""
    return any(
        entry.name.lower() in _README_NAMES and entry.is_file() and entry.stat().st_size > 0
        for entry in module_root.iterdir()
    )
