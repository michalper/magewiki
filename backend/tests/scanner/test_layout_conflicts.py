from app.scanner.layout_conflicts import (
    LayoutOpRow,
    detect_layout_move_conflicts,
    detect_layout_removed_element_used,
)


def _row(
    module_id: int,
    op: str,
    element: str,
    *,
    area: str = "frontend",
    handle: str = "catalog_product_view",
    target: str | None = None,
    line: int = 1,
) -> LayoutOpRow:
    return LayoutOpRow(
        module_id=module_id,
        module_name=f"Vendor_M{module_id}",
        area=area,
        handle=handle,
        op=op,
        element_name=element,
        target=target,
        file_path=f"view/{area}/layout/{handle}.xml",
        line=line,
    )


def test_removed_element_still_referenced_flags_both_modules():
    findings = detect_layout_removed_element_used(
        [
            _row(1, "remove", "product.info.sku", line=4),
            _row(2, "reference", "product.info.sku", line=7),
            _row(2, "move", "product.info.sku", target="content", line=9),
        ]
    )

    by_module = dict(findings)
    assert set(by_module) == {1, 2}
    assert by_module[1].check_type == "layout_removed_element_used"
    assert by_module[1].severity == "warning"
    assert by_module[1].line == 4
    assert "Removes layout element `product.info.sku`" in by_module[1].message
    assert "Vendor_M2" in by_module[1].message
    # The user side cites its own first matching line, once.
    assert by_module[2].line == 7
    assert by_module[2].file_path == "view/frontend/layout/catalog_product_view.xml"
    assert "removed on the same page by Vendor_M1" in by_module[2].message


def test_removal_in_default_reaches_every_page_of_the_area():
    findings = detect_layout_removed_element_used(
        [
            _row(1, "remove", "header", handle="default"),
            _row(2, "reference", "header", handle="checkout_index_index"),
        ]
    )
    assert {mid for mid, _ in findings} == {1, 2}


def test_page_removal_of_an_element_customised_in_default_is_not_a_conflict():
    # Magento core does this itself: admin_login removes `header`, which other
    # modules add to in default.xml.
    findings = detect_layout_removed_element_used(
        [
            _row(1, "remove", "header", area="adminhtml", handle="admin_login"),
            _row(2, "reference", "header", area="adminhtml", handle="default"),
        ]
    )
    assert findings == []


def test_base_area_overlaps_both_areas_but_frontend_and_adminhtml_do_not():
    assert detect_layout_removed_element_used(
        [_row(1, "remove", "x", area="base"), _row(2, "reference", "x", area="adminhtml")]
    )
    assert detect_layout_removed_element_used(
        [_row(1, "remove", "x", area="frontend"), _row(2, "reference", "x", area="base")]
    )
    assert (
        detect_layout_removed_element_used(
            [_row(1, "remove", "x", area="frontend"), _row(2, "reference", "x", area="adminhtml")]
        )
        == []
    )


def test_no_conflict_for_own_module_other_page_or_other_element():
    assert (
        detect_layout_removed_element_used(
            [
                _row(1, "remove", "x"),
                _row(1, "reference", "x"),
                _row(2, "reference", "x", handle="cms_index_index"),
                _row(3, "reference", "y"),
                _row(4, "declare_block", "x"),
            ]
        )
        == []
    )


def test_several_removers_and_users_are_each_listed():
    findings = detect_layout_removed_element_used(
        [
            _row(1, "remove", "x"),
            _row(2, "remove", "x"),
            _row(3, "reference", "x"),
        ]
    )
    by_module = dict(findings)
    assert set(by_module) == {1, 2, 3}
    assert "removed on the same page by Vendor_M1, Vendor_M2" in by_module[3].message


def test_move_to_different_destinations_flags_every_module():
    findings = detect_layout_move_conflicts(
        [
            _row(1, "move", "product.info.stock.sku", target="product.info.main", line=5),
            _row(2, "move", "product.info.stock.sku", target="product.info.extrahint", line=8),
        ]
    )
    by_module = dict(findings)
    assert set(by_module) == {1, 2}
    assert by_module[1].check_type == "layout_move_conflict"
    assert by_module[1].line == 5
    assert "to `product.info.main`" in by_module[1].message
    assert "Vendor_M2 (to `product.info.extrahint`)" in by_module[1].message
    assert by_module[2].line == 8


def test_moves_that_agree_or_differ_in_page_or_module_are_not_conflicts():
    assert (
        detect_layout_move_conflicts(
            [
                # Same destination from two modules.
                _row(1, "move", "a", target="content"),
                _row(2, "move", "a", target="content"),
                # Same module moving twice.
                _row(3, "move", "b", target="content"),
                _row(3, "move", "b", target="sidebar"),
                # Different pages.
                _row(4, "move", "c", target="content"),
                _row(5, "move", "c", target="sidebar", handle="cms_index_index"),
                # Not a move.
                _row(6, "reference", "a"),
            ]
        )
        == []
    )
