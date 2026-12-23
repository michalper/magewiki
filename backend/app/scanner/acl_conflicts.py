from dataclasses import dataclass

from app.scanner.dto import QualityFinding
from app.scanner.duplicate_id_conflict import detect_duplicate_id_conflict


@dataclass
class AclResourceRow:
    module_id: int
    module_name: str
    resource_id: str
    title: str | None


def detect_acl_resource_conflicts(resources: list[AclResourceRow]) -> list[tuple[int, QualityFinding]]:
    """Cross-module acl.xml conflicts: two or more modules declaring a
    <resource> with the exact same id. Real impact, not theoretical --
    Magento merges every installed module's ACL resource tree into one by
    id, so a duplicate id is genuinely ambiguous, same risk class as a
    duplicate webapi.xml route -- see webapi_conflicts.py's docstring for
    the identical reasoning. Only
    modules that give the id different titles conflict: repeating the id
    without a title, or with the same one, is how a module extends another
    module's declaration.
    """
    return detect_duplicate_id_conflict(
        resources,
        "resource_id",
        "acl_resource_conflict",
        lambda resource_id, who: (
            f'Multiple modules give a different title to the same acl.xml `<resource id="{resource_id}">`: {who} — '
            "Magento merges every module's ACL resource tree by id, "
            "so one module's declaration silently wins depending on module load order."
        ),
        differing_attr="title",
    )
