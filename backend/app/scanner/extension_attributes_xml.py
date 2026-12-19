from pathlib import Path
from typing import cast

from app.scanner.dto import ExtensionAttributeEntry
from app.scanner.xml_parse_utils import parse_xml_root


def parse_extension_attributes_xml(path: Path) -> list[ExtensionAttributeEntry]:
    """Parse a module's etc/extension_attributes.xml: every field it adds to a
    data interface (`<extension_attributes for="...Interface"><attribute
    code="..." type="..."/>`). Facts come from the parser, not the LLM.

    Like layout files (Phase 32), deliberately not in hashing.py's
    _FIXED_FILES and not fed to the synthesis prompt: nothing AI-written
    depends on it, so it needs no LLM analysis of its own; the rows are
    rewritten on every scan.
    """
    root = parse_xml_root(path)
    if root is None:
        return []

    entries: list[ExtensionAttributeEntry] = []
    for block in root.iter("extension_attributes"):
        for_interface = block.get("for")
        if not for_interface:
            continue
        for attribute in block.iter("attribute"):
            code = attribute.get("code")
            attr_type = attribute.get("type")
            if not code or not attr_type:
                continue
            entries.append(
                ExtensionAttributeEntry(
                    for_interface=for_interface,
                    code=code,
                    attr_type=attr_type,
                    # lxml's stubs type sourceline loosely; for a parsed file it
                    # is the element's 1-based line number.
                    line=cast(int | None, attribute.sourceline),
                )
            )
    return entries
