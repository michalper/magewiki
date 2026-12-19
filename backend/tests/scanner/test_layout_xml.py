from pathlib import Path

from app.scanner.dto import LayoutOpEntry
from app.scanner.layout_xml import parse_layout_xml, parse_module_layouts

_LAYOUT_XML = """<?xml version="1.0"?>
<page xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
    <body>
        <referenceContainer name="content">
            <block class="Vendor\\Module\\Block\\Banner" name="vendor.banner"/>
            <container name="vendor.wrapper"/>
        </referenceContainer>
        <referenceBlock name="product.info.sku" remove="true"/>
        <referenceBlock name="product.info.price" remove="false"/>
        <remove name="old.block"/>
        <move element="vendor.banner" destination="sidebar.main"/>
    </body>
</page>
"""


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def test_parse_layout_xml_reads_every_operation(tmp_path: Path):
    path = _write(tmp_path / "catalog_product_view.xml", _LAYOUT_XML)

    ops = parse_layout_xml(path, "frontend", "view/frontend/layout/catalog_product_view.xml")

    def op(kind: str, name: str, target: str | None, line: int) -> LayoutOpEntry:
        return LayoutOpEntry(
            area="frontend",
            handle="catalog_product_view",
            op=kind,
            element_name=name,
            target=target,
            file_path="view/frontend/layout/catalog_product_view.xml",
            line=line,
        )

    assert ops == [
        op("reference", "content", None, 4),
        op("declare_block", "vendor.banner", "Vendor\\Module\\Block\\Banner", 5),
        op("declare_container", "vendor.wrapper", None, 6),
        op("remove", "product.info.sku", None, 8),
        op("reference", "product.info.price", None, 9),
        op("remove", "old.block", None, 10),
        op("move", "vendor.banner", "sidebar.main", 11),
    ]


def test_parse_layout_xml_skips_elements_without_a_name(tmp_path: Path):
    path = _write(
        tmp_path / "default.xml",
        '<?xml version="1.0"?><page><body><block class="X"/><referenceBlock/><remove/>'
        '<move destination="content"/></body></page>',
    )
    assert parse_layout_xml(path, "frontend", "default.xml") == []


def test_parse_layout_xml_missing_and_malformed(tmp_path: Path):
    assert parse_layout_xml(tmp_path / "missing.xml", "frontend", "missing.xml") == []
    path = _write(tmp_path / "broken.xml", "<page><body><unclosed>")
    assert parse_layout_xml(path, "frontend", "broken.xml") == []


def test_parse_module_layouts_reads_every_area_with_relative_paths(tmp_path: Path):
    for area in ("base", "frontend", "adminhtml"):
        _write(
            tmp_path / "view" / area / "layout" / "default.xml",
            f'<?xml version="1.0"?><page><body><referenceBlock name="{area}.block"/></body></page>',
        )
    # Not a layout file, and not under a known area.
    _write(tmp_path / "view" / "frontend" / "layout" / "notes.txt", "ignored")
    _write(
        tmp_path / "view" / "email" / "layout" / "default.xml",
        '<?xml version="1.0"?><page><body><referenceBlock name="ignored"/></body></page>',
    )

    ops = parse_module_layouts(tmp_path)

    assert [(o.area, o.element_name, o.file_path) for o in ops] == [
        ("base", "base.block", "view/base/layout/default.xml"),
        ("frontend", "frontend.block", "view/frontend/layout/default.xml"),
        ("adminhtml", "adminhtml.block", "view/adminhtml/layout/default.xml"),
    ]


def test_parse_module_layouts_with_no_view_dir(tmp_path: Path):
    assert parse_module_layouts(tmp_path) == []


def test_parse_module_layouts_skips_a_symlinked_layout_dir(tmp_path: Path):
    outside = tmp_path / "outside"
    _write(
        outside / "default.xml",
        '<?xml version="1.0"?><page><body><referenceBlock name="secret"/></body></page>',
    )
    module_root = tmp_path / "module"
    (module_root / "view" / "frontend").mkdir(parents=True)
    (module_root / "view" / "frontend" / "layout").symlink_to(outside, target_is_directory=True)

    assert parse_module_layouts(module_root) == []
