from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ModuleHistorySnapshot, ModuleRemoval


@dataclass
class FleetTrendPoint:
    scanned_at: datetime
    total_findings: int
    counts: dict[str, int]


async def get_fleet_trend(session: AsyncSession) -> list[FleetTrendPoint]:
    """One point per scan that changed something, fleet-wide, oldest first --
    "is the whole fleet getting better or worse," not just one module's own
    history (GET /modules/{id}/history already answers that). No new
    scanning or parsing: Phase 16 already writes a snapshot on every change.

    module_history_snapshots is deduplicated per module (one row per
    *change*, not per scan -- see app/scanner/history.py), so there's no
    single "fleet state at date X" to read directly: reconstructing one
    means carrying each module's own last-known finding_counts forward as
    the combined timeline advances. Done here in Python rather than a SQL
    lateral join -- simpler and safer for a timeline this sparse (snapshot
    *events*, not daily samples), and the whole fleet's history comfortably
    fits in memory at this project's scale.

    All snapshots of one scan are written in one transaction, so they share
    their `scanned_at` (Postgres's now()) and become one point.

    `counts` carries the same per-check_type breakdown forward, not just its
    sum -- `total_findings` is now derived from it (sum(counts.values())),
    kept as its own field so existing consumers (FleetTrendChart) don't need
    to change. A check_type that drops to 0 is removed from `counts` rather
    than kept at 0, so a point's keys are always "categories with real,
    current findings," not every category ever seen.

    A module that is gone from disk counts until the scan that noticed it.
    """
    rows = (
        await session.execute(
            select(
                ModuleHistorySnapshot.module_id,
                ModuleHistorySnapshot.scanned_at,
                ModuleHistorySnapshot.finding_counts,
            ).order_by(ModuleHistorySnapshot.scanned_at.asc())
        )
    ).all()

    events: list[tuple[datetime, tuple[str, int], dict[str, int]]] = [
        (scanned_at, ("module", module_id), finding_counts) for module_id, scanned_at, finding_counts in rows
    ]
    for removal in await session.scalars(select(ModuleRemoval)):
        key = ("removed", removal.id)
        events.extend((datetime.fromisoformat(at), key, finding_counts) for at, finding_counts in removal.history)
        if removal.history:
            events.append((removal.removed_at, key, {}))
    events.sort(key=lambda event: event[0])

    latest_by_module: dict[tuple[str, int], dict[str, int]] = {}
    fleet_counts: dict[str, int] = {}
    points: list[FleetTrendPoint] = []
    for scanned_at, key, finding_counts in events:
        previous = latest_by_module.get(key, {})
        for check_type, count in previous.items():
            fleet_counts[check_type] = fleet_counts.get(check_type, 0) - count
        for check_type, count in finding_counts.items():
            fleet_counts[check_type] = fleet_counts.get(check_type, 0) + count
        latest_by_module[key] = dict(finding_counts)

        if points and points[-1].scanned_at == scanned_at:
            points.pop()
        snapshot_counts = {k: v for k, v in fleet_counts.items() if v != 0}
        points.append(
            FleetTrendPoint(
                scanned_at=scanned_at, total_findings=sum(snapshot_counts.values()), counts=snapshot_counts
            )
        )
    return points
