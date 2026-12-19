from pathlib import Path

from app.scanner.dto import ExtensionAttributeEntry
from app.scanner.extension_attributes_xml import parse_extension_attributes_xml

_XML = """<?xml version="1.0"?>
<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
    <extension_attributes for="Magento\\Sales\\Api\\Data\\OrderInterface">
        <attribute code="delivery_date" type="string"/>
        <attribute code="gift_note" type="Vendor\\Module\\Api\\Data\\NoteInterface">
            <resources>
                <resource ref="Vendor_Module::notes"/>
            </resources>
        </attribute>
    </extension_attributes>
    <extension_attributes for="Magento\\Catalog\\Api\\Data\\ProductInterface">
        <attribute code="badge" type="string[]"/>
    </extension_attributes>
</config>
"""


def test_parse_extension_attributes_xml_reads_every_attribute(tmp_path: Path):
    path = tmp_path / "extension_attributes.xml"
    path.write_text(_XML, encoding="utf-8")

    assert parse_extension_attributes_xml(path) == [
        ExtensionAttributeEntry("Magento\\Sales\\Api\\Data\\OrderInterface", "delivery_date", "string", 4),
        ExtensionAttributeEntry(
            "Magento\\Sales\\Api\\Data\\OrderInterface", "gift_note", "Vendor\\Module\\Api\\Data\\NoteInterface", 5
        ),
        ExtensionAttributeEntry("Magento\\Catalog\\Api\\Data\\ProductInterface", "badge", "string[]", 12),
    ]


def test_parse_extension_attributes_xml_skips_incomplete_declarations(tmp_path: Path):
    path = tmp_path / "extension_attributes.xml"
    path.write_text(
        '<?xml version="1.0"?><config>'
        '<extension_attributes><attribute code="no_for" type="string"/></extension_attributes>'
        '<extension_attributes for="X"><attribute type="string"/><attribute code="no_type"/></extension_attributes>'
        "</config>",
        encoding="utf-8",
    )
    assert parse_extension_attributes_xml(path) == []


def test_parse_extension_attributes_xml_missing_and_malformed(tmp_path: Path):
    assert parse_extension_attributes_xml(tmp_path / "extension_attributes.xml") == []
    path = tmp_path / "broken.xml"
    path.write_text("<config><unclosed>", encoding="utf-8")
    assert parse_extension_attributes_xml(path) == []
