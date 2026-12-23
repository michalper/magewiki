from collections import defaultdict
from dataclasses import dataclass

from app.scanner.dto import QualityFinding


@dataclass
class PreferenceRow:
    module_id: int
    module_name: str
    for_type: str
    preference_type: str
    area: str = "global"


def detect_preference_conflicts(preferences: list[PreferenceRow]) -> list[tuple[int, QualityFinding]]:
    """Cross-module di.xml <preference> conflicts: two or more modules declaring
    a different implementation for the same interface. Real impact, not
    theoretical — Magento's DI compiler resolves each interface to exactly one
    preference, picked by module-sequence order; unlike a <plugin>'s explicit
    sortOrder or a documented override mechanism, a second module declaring its
    own preference for an interface someone else already owns has no
    deliberate layering intent behind it — one implementation silently wins
    and the other module's own preference is never actually used, which can
    be very hard to notice (the losing module keeps working as if its
    preference were active).

    Same "flag a concrete, certain conflict" pragmatism as
    plugin_conflicts.py/composer_conflicts.py/webapi_conflicts.py/
    db_schema_conflicts.py: only a genuine disagreement (different
    preference_type for the same for_type) is flagged, never a same-author
    restatement of the identical preference.

    Compared within one area only: a declaration in etc/<area>/ replacing the
    global one is how Magento means areas to be used, not a conflict.
    """
    groups: dict[tuple[str, str], list[PreferenceRow]] = defaultdict(list)
    for p in preferences:
        groups[(p.area, p.for_type)].append(p)

    findings: list[tuple[int, QualityFinding]] = []

    for (area, for_type), group in groups.items():
        module_ids = {p.module_id for p in group}
        if len(module_ids) < 2:
            continue  # same-author overlap -- not a cross-module conflict

        distinct_types = {p.preference_type for p in group}
        if len(distinct_types) < 2:
            continue  # every module agrees on the same implementation -- not a conflict

        di_file = "di.xml" if area == "global" else f"di.xml ({area} area)"
        who = ", ".join(sorted({f"{p.module_name} -> {p.preference_type}" for p in group}))
        message = (
            f"Multiple modules declare a {di_file} `<preference for=\"{for_type}\">`: {who} — "
            "Magento resolves each interface to exactly one preference by module-sequence order; "
            "one module's implementation silently wins and the other's is never actually used."
        )
        findings.extend(
            (
                module_id,
                QualityFinding(
                    check_type="preference_conflict",
                    severity="warning",
                    file_path=None,
                    line=None,
                    message=message,
                ),
            )
            for module_id in module_ids
        )

    return findings
