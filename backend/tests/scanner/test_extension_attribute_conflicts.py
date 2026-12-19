from app.scanner.extension_attribute_conflicts import (
    ExtensionAttributeRow,
    detect_extension_attribute_type_conflicts,
)

_ORDER = "Magento\\Sales\\Api\\Data\\OrderInterface"


def _row(module_id: int, code: str, attr_type: str, *, interface: str = _ORDER, line: int = 4) -> ExtensionAttributeRow:
    return ExtensionAttributeRow(module_id, f"Vendor_M{module_id}", interface, code, attr_type, line)


def test_same_attribute_with_different_types_flags_every_module():
    findings = detect_extension_attribute_type_conflicts(
        [_row(1, "delivery_date", "string", line=4), _row(2, "delivery_date", "int", line=7)]
    )

    by_module = dict(findings)
    assert set(by_module) == {1, 2}
    first = by_module[1]
    assert first.check_type == "extension_attribute_type_conflict"
    assert first.severity == "warning"
    assert first.file_path == "etc/extension_attributes.xml"
    assert first.line == 4
    assert first.message.startswith(f"Adds extension attribute `delivery_date` to `{_ORDER}` as `string`")
    assert "Vendor_M2 (`int`)" in first.message
    assert by_module[2].line == 7
    assert "Vendor_M1 (`string`)" in by_module[2].message


def test_a_module_declaring_the_attribute_twice_cites_its_first_line():
    findings = detect_extension_attribute_type_conflicts(
        [_row(1, "x", "string", line=9), _row(1, "x", "string", line=3), _row(2, "x", "int")]
    )
    assert dict(findings)[1].line == 3


def test_no_conflict_for_same_type_same_module_or_different_interface():
    assert (
        detect_extension_attribute_type_conflicts(
            [
                # Same type from two modules (Magento core does this itself).
                _row(1, "video_content", "VideoContentInterface"),
                _row(2, "video_content", "VideoContentInterface"),
                # One module, two types.
                _row(3, "own", "string"),
                _row(3, "own", "int"),
                # Same code on different interfaces.
                _row(4, "shared", "string"),
                _row(5, "shared", "int", interface="Magento\\Catalog\\Api\\Data\\ProductInterface"),
            ]
        )
        == []
    )
