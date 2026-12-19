from collections import defaultdict
from dataclasses import dataclass

from app.scanner.dto import QualityFinding

EXTENSION_ATTRIBUTES_FILE = "etc/extension_attributes.xml"


@dataclass
class ExtensionAttributeRow:
    module_id: int
    module_name: str
    for_interface: str
    code: str
    attr_type: str
    line: int | None


def detect_extension_attribute_type_conflicts(
    rows: list[ExtensionAttributeRow],
) -> list[tuple[int, QualityFinding]]:
    """Two or more modules add the same extension attribute (same interface,
    same code) with different types. Magento merges every module's
    extension_attributes.xml by code, so a later module silently replaces the
    earlier module's type, and code expecting the first type gets something
    else. Each module involved gets one finding, citing its own line.

    The same code with the same type is not flagged: Magento core itself does
    that once (Catalog and ProductVideo both declare `video_content`), and it
    is harmless. Type conflicts are 0 on a clean core.
    """
    groups: dict[tuple[str, str], list[ExtensionAttributeRow]] = defaultdict(list)
    for r in rows:
        groups[(r.for_interface, r.code)].append(r)

    findings: list[tuple[int, QualityFinding]] = []
    for (for_interface, code), group in sorted(groups.items()):
        if len({r.module_id for r in group}) < 2 or len({r.attr_type for r in group}) < 2:
            continue
        by_module: dict[int, list[ExtensionAttributeRow]] = defaultdict(list)
        for r in group:
            by_module[r.module_id].append(r)
        for module_id, own in sorted(by_module.items()):
            row = min(own, key=lambda r: r.line or 0)
            others = ", ".join(
                sorted({f"{r.module_name} (`{r.attr_type}`)" for r in group if r.module_id != module_id})
            )
            findings.append(
                (
                    module_id,
                    QualityFinding(
                        check_type="extension_attribute_type_conflict",
                        severity="warning",
                        file_path=EXTENSION_ATTRIBUTES_FILE,
                        line=row.line,
                        message=(
                            f"Adds extension attribute `{code}` to `{for_interface}` as `{row.attr_type}`, "
                            f"but {others} add it with a different type — Magento keeps only one of them, "
                            "depending on module load order."
                        ),
                    ),
                )
            )
    return findings
