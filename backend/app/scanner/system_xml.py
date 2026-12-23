from collections.abc import Iterator
from pathlib import Path

from lxml import etree

from app.scanner.dto import ConfigFieldEntry
from app.scanner.xml_parse_utils import parse_xml_root


def parse_system_xml(path: Path) -> list[ConfigFieldEntry]:
    """Parse a module's etc/adminhtml/system.xml into structured facts — admin
    config fields a module adds, each with the path used by
    scopeConfig->getValue() in PHP. Closes what the synthesis prompt previously
    asked the LLM to guess ("system.xml-style configuration keys evident from the
    facts above") with a real, parsed fact. Same role lxml plays for di.xml/
    events.xml: facts come from the parser, not the LLM.

    Follows what Magento itself does with the file: groups nest to any depth and
    add a path segment each (stored as group_id "outer/inner"), a field's own
    <config_path> replaces its position as the path, and <include> pulls in
    another file of the module (all of Magento_Paypal's fields but a few).
    """
    root = parse_xml_root(path)
    if root is None:
        return []
    # The same file can be included in several places; one path is one field.
    fields = {(f.section_id, f.group_id, f.field_id): f for f in _fields(root, [], path.parent, frozenset())}
    return list(fields.values())


def _fields(
    parent: etree._Element, trail: list[str], base: Path, including: frozenset[Path]
) -> Iterator[ConfigFieldEntry]:
    for el in parent:
        if el.tag == "system":
            yield from _fields(el, trail, base, including)
        elif el.tag in ("section", "group"):
            if element_id := el.get("id"):
                yield from _fields(el, [*trail, element_id], base, including)
        elif el.tag == "field":
            if entry := _field(el, trail):
                yield entry
        elif el.tag == "include":
            # "Vendor_Module::system/file.xml". Untrusted input, so it may not
            # lead out of the module; another module's file isn't found here.
            included = (base / (el.get("path") or "").partition("::")[2]).resolve()
            if included in including or not included.is_relative_to(base.resolve()):
                continue
            root = parse_xml_root(included)
            if root is not None:
                yield from _fields(root, trail, base, including | {included})


def _field(el: etree._Element, trail: list[str]) -> ConfigFieldEntry | None:
    field_id = el.get("id")
    if not field_id or len(trail) < 2:
        return None
    segments = [*trail, field_id]
    config_path = (el.findtext("config_path") or "").strip().split("/")
    if len(config_path) >= 3:
        segments = config_path
    label = (el.findtext("label") or "").strip()
    return ConfigFieldEntry(
        section_id=segments[0],
        group_id="/".join(segments[1:-1]),
        field_id=segments[-1],
        label=label or None,
        field_type=el.get("type"),
    )
