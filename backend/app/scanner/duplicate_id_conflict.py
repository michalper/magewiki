from collections import defaultdict
from collections.abc import Callable
from typing import Any

from app.scanner.dto import QualityFinding


def detect_duplicate_id_conflict(
    rows: list[Any],
    id_attr: str,
    check_type: str,
    message: Callable[[str, str], str],
    differing_attr: str | None = None,
) -> list[tuple[int, QualityFinding]]:
    """Shared algorithm behind every "two or more modules declare the same
    <X id=...>" cross-module conflict check (acl/indexer/mview/widget/menu) --
    Magento merges each of these into one global-by-id table/tree/menu, so an
    exact id collision across modules is genuinely ambiguous (or, for
    menu.xml, a confirmed hard compile-time error -- still flagged the same
    way; the exact wording is each caller's own `message`). Same-author
    restatement of the identical id (every matching row from one module) is
    not flagged, only a real cross-module collision.

    Extracted after a whole-project code review found 5 call sites had
    copied this exact algorithm byte-for-byte, differing only in the row's
    id field name, the check_type, and the message text -- each of those 5
    now just supplies `id_attr`/`check_type`/`message` and keeps its own
    dataclass, public function name, and docstring unchanged.

    `rows` elements only need a `.module_id: int`, a `.module_name: str`,
    and whatever string attribute `id_attr` names (not a shared base class,
    since each caller's dataclass -- IndexerRow, MviewRow, WidgetRow,
    MenuItemRow, AclResourceRow -- is constructed positionally from a raw DB
    row in orchestrator.py and names its id field differently on purpose,
    for clarity at each of those call sites).

    With `differing_attr`, a shared id only counts when the modules also
    disagree on that attribute. Magento modules routinely repeat another
    module's id to extend it (nesting an ACL resource, adding an indexer
    dependency or an mview subscription), leaving the attribute out or
    repeating the same value; both merge cleanly. Without this, a clean
    Magento core reports hundreds of false conflicts.
    """
    groups: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        if differing_attr is not None and getattr(row, differing_attr) is None:
            continue  # extends the id without redefining it
        groups[getattr(row, id_attr)].append(row)

    findings: list[tuple[int, QualityFinding]] = []
    for id_value, group in groups.items():
        module_ids = {row.module_id for row in group}
        if len(module_ids) < 2:
            continue  # same-author overlap -- not a cross-module conflict
        if differing_attr is not None and len({getattr(row, differing_attr) for row in group}) < 2:
            continue  # every module defines it the same way

        who = ", ".join(sorted({row.module_name for row in group}))
        finding_message = message(id_value, who)
        findings.extend(
            (
                module_id,
                QualityFinding(
                    check_type=check_type,
                    severity="warning",
                    file_path=None,
                    line=None,
                    message=finding_message,
                ),
            )
            for module_id in module_ids
        )

    return findings
