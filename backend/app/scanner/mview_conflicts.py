from dataclasses import dataclass

from app.scanner.dto import QualityFinding
from app.scanner.duplicate_id_conflict import detect_duplicate_id_conflict


@dataclass
class MviewRow:
    module_id: int
    module_name: str
    view_id: str
    class_name: str | None


def detect_mview_conflicts(mviews: list[MviewRow]) -> list[tuple[int, QualityFinding]]:
    """Cross-module mview.xml conflicts: two or more modules declaring a
    <view> with the exact same id. Real impact, not theoretical -- Magento
    merges every installed module's mview declarations into one table by
    id, so a duplicate id is genuinely ambiguous, same risk class as a
    duplicate indexer.xml id or acl.xml resource id. Only
    modules that give the id different classes conflict: repeating the id
    without a class, or with the same one, is how a module extends another
    module's declaration.
    """
    return detect_duplicate_id_conflict(
        mviews,
        "view_id",
        "view_id_conflict",
        lambda view_id, who: (
            f'Multiple modules give a different class to the same mview.xml `<view id="{view_id}">`: {who} — '
            "Magento merges every module's mview table by id, "
            "so one module's declaration silently wins depending on module load order."
        ),
        differing_attr="class_name",
    )
