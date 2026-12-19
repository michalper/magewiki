from collections import defaultdict
from dataclasses import dataclass

from app.scanner.dto import QualityFinding


@dataclass
class LayoutOpRow:
    module_id: int
    module_name: str
    area: str
    handle: str
    op: str
    element_name: str
    target: str | None
    file_path: str
    line: int | None


def _areas_overlap(a: str, b: str) -> bool:
    # view/base layouts apply to both frontend and adminhtml.
    return a == b or "base" in (a, b)


def _removal_reaches(remove_handle: str, use_handle: str) -> bool:
    # A removal in `default` applies to every page of its area. The reverse is
    # deliberately not a conflict: one page removing an element that other
    # modules customise everywhere (the admin login page dropping `header`) is
    # how Magento core itself works -- counting it fired 7 times on a clean core.
    return remove_handle in (use_handle, "default")


def _first(rows: list[LayoutOpRow]) -> LayoutOpRow:
    return min(rows, key=lambda r: (r.file_path, r.line or 0))


def detect_layout_removed_element_used(rows: list[LayoutOpRow]) -> list[tuple[int, QualityFinding]]:
    """Module A removes a layout element (`<referenceBlock remove="true">` or
    `<remove>`) that another module B still references or moves on a page
    where the removal applies -- same area (base counts as both), and either
    the same handle or a removal in `default`, which reaches every page. B's changes to that element then
    silently never render. Each module involved gets one finding per element,
    citing its own first matching line.

    Deliberately narrow: "two modules touch the same block" alone fires 216
    times on a clean Magento core (everyone references `content`), so only a
    removal that cancels another module's work is reported. This rule is 0 on
    a clean core.
    """
    removes = [r for r in rows if r.op == "remove"]
    uses = [r for r in rows if r.op in ("reference", "move")]
    uses_by_element: dict[str, list[LayoutOpRow]] = defaultdict(list)
    for u in uses:
        uses_by_element[u.element_name].append(u)

    remover_rows: dict[tuple[str, int], list[LayoutOpRow]] = defaultdict(list)
    user_rows: dict[tuple[str, int], list[LayoutOpRow]] = defaultdict(list)
    names: dict[int, str] = {}
    for r in removes:
        for u in uses_by_element.get(r.element_name, []):
            if u.module_id == r.module_id:
                continue
            if not (_areas_overlap(r.area, u.area) and _removal_reaches(r.handle, u.handle)):
                continue
            remover_rows[(r.element_name, r.module_id)].append(r)
            user_rows[(r.element_name, u.module_id)].append(u)
            names[r.module_id] = r.module_name
            names[u.module_id] = u.module_name

    def others(element: str, side: dict[tuple[str, int], list[LayoutOpRow]]) -> str:
        return ", ".join(sorted(names[mid] for (el, mid) in side if el == element))

    findings: list[tuple[int, QualityFinding]] = []
    for (element, module_id), group in sorted(remover_rows.items()):
        row = _first(group)
        findings.append(
            (
                module_id,
                QualityFinding(
                    check_type="layout_removed_element_used",
                    severity="warning",
                    file_path=row.file_path,
                    line=row.line,
                    message=(
                        f"Removes layout element `{element}`, which is still referenced or moved on the same page by "
                        f"{others(element, user_rows)} — those changes to it never render."
                    ),
                ),
            )
        )
    for (element, module_id), group in sorted(user_rows.items()):
        row = _first(group)
        findings.append(
            (
                module_id,
                QualityFinding(
                    check_type="layout_removed_element_used",
                    severity="warning",
                    file_path=row.file_path,
                    line=row.line,
                    message=(
                        f"Changes layout element `{element}`, which is removed on the same page by "
                        f"{others(element, remover_rows)} — this module's change to it never renders."
                    ),
                ),
            )
        )
    return findings


def detect_layout_move_conflicts(rows: list[LayoutOpRow]) -> list[tuple[int, QualityFinding]]:
    """Two or more modules `<move>` the same element on the same page (area and
    handle) to different destinations. Magento applies the moves in module
    load order, so only one of them takes effect and the others are silently
    lost. The same destination from several modules is not a conflict. Each
    module gets one finding per page, citing its own move. 0 on a clean core.
    """
    groups: dict[tuple[str, str, str], list[LayoutOpRow]] = defaultdict(list)
    for r in rows:
        if r.op == "move":
            groups[(r.area, r.handle, r.element_name)].append(r)

    findings: list[tuple[int, QualityFinding]] = []
    for (area, handle, element), group in sorted(groups.items()):
        if len({r.module_id for r in group}) < 2 or len({r.target for r in group}) < 2:
            continue
        by_module: dict[int, list[LayoutOpRow]] = defaultdict(list)
        for r in group:
            by_module[r.module_id].append(r)
        for module_id, own in sorted(by_module.items()):
            row = _first(own)
            elsewhere = ", ".join(
                sorted(
                    {f"{r.module_name} (to `{r.target}`)" for r in group if r.module_id != module_id}
                )
            )
            findings.append(
                (
                    module_id,
                    QualityFinding(
                        check_type="layout_move_conflict",
                        severity="warning",
                        file_path=row.file_path,
                        line=row.line,
                        message=(
                            f"Moves layout element `{element}` to `{row.target}` on {area} page `{handle}`, "
                            f"but {elsewhere} also move it — only one move takes effect, depending on "
                            "module load order."
                        ),
                    ),
                )
            )
    return findings
