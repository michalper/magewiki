from pathlib import Path
from typing import cast

from app.scanner.dto import LayoutOpEntry
from app.scanner.xml_parse_utils import parse_xml_root

LAYOUT_AREAS = ("base", "frontend", "adminhtml")


def parse_module_layouts(module_root: Path) -> list[LayoutOpEntry]:
    """Parse every view/{base,frontend,adminhtml}/layout/*.xml of one module
    into layout operations: which blocks/containers it declares, references,
    removes or moves, on which page handle (the file name without .xml).
    Facts come from the parser, not the LLM, same as every other XML here.

    Deliberately not added to hashing.py's _FIXED_FILES, unlike the other fact
    files: every hashed file also gets its own LLM analysis (a large module
    has hundreds of layout files -- 846 in Magento core alone), and layout
    facts don't feed the synthesis prompt, so nothing AI-written goes stale
    when one changes. The rows are rewritten on every scan regardless.
    """
    entries: list[LayoutOpEntry] = []
    for area in LAYOUT_AREAS:
        layout_dir = module_root / "view" / area / "layout"
        # A symlinked layout dir could point anywhere on the host; is_safe_to_read
        # in parse_xml_root only covers a symlinked file, not a symlinked parent.
        if not layout_dir.is_dir() or layout_dir.is_symlink():
            continue
        for path in sorted(layout_dir.glob("*.xml")):
            entries.extend(parse_layout_xml(path, area, str(path.relative_to(module_root))))
    return entries


def parse_layout_xml(path: Path, area: str, relative_path: str) -> list[LayoutOpEntry]:
    root = parse_xml_root(path)
    if root is None:
        return []

    handle = path.stem
    entries: list[LayoutOpEntry] = []

    def add(op: str, name: str, target: str | None, line: int | None) -> None:
        entries.append(
            LayoutOpEntry(
                area=area,
                handle=handle,
                op=op,
                element_name=name,
                target=target,
                file_path=relative_path,
                line=line,
            )
        )

    for el in root.iter("block", "container", "referenceBlock", "referenceContainer", "remove", "move"):
        tag = el.tag
        # lxml's stubs type sourceline loosely; for a parsed file it is the
        # element's 1-based line number.
        line = cast(int | None, el.sourceline)
        if tag == "move":
            element = el.get("element")
            if element:
                add("move", element, el.get("destination"), line)
            continue
        name = el.get("name")
        if not name:
            continue
        if tag == "block":
            add("declare_block", name, el.get("class"), line)
        elif tag == "container":
            add("declare_container", name, None, line)
        elif tag == "remove" or el.get("remove") == "true":
            add("remove", name, None, line)
        else:
            add("reference", name, None, line)
    return entries
