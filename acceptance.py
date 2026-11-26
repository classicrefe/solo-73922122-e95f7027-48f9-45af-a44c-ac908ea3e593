"""纸带实物分段验收的纯逻辑（不依赖 Flask / 数据库）。

概念
----
- 一次登记（Inspection）是纸带的一段 [start, end]（拍格，含端点），
  以及在这段里看到的全部孔 holes：``{格号: frozenset(音名)}``。
  没有列孔的格读作「空格」（读数为空集合），所以查过的空段同样有效。
- kind="check" 是普通检查：其读数追加到区间内每一格；
  kind="recheck" 是复查：按格覆盖此区间内此前的全部实测读数，
  区间外的读数原样保留。
- 同一格上若并存互不一致的读数，该格即「待复查」（读数有出入）。
  复查或下一次普通检查都按上面的回放规则重新计算，因此冲突可以
  被复查消掉，也可以在复查后因新的普通检查再次出现。
- 只有「已查且无冲突」的格才拿去和当前有效排样对照：
  排样有、实测没有 = 漏打；实测有、排样没有 = 多打。
- 交付判定要求：实物总格数已填、与曲目格数相符、当前排样可用，
  并且整卷 1..N 全部查过、格格读数一致、无漏打无多打。
  格数不符或排样不可用时 comparison_active=False，调用方应暂停
  孔位对照与交付判定，但实测记录与覆盖/冲突结论仍可保留展示。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping

CHECK = "check"
RECHECK = "recheck"


@dataclass(frozen=True)
class Inspection:
    """一次分段登记。holes 只含有孔的格；段内其余格读作空。"""

    id: int
    start: int
    end: int
    kind: str = CHECK
    holes: Mapping[int, frozenset[str]] = field(default_factory=dict)
    created_at: str = ""


@dataclass(frozen=True)
class Reading:
    """某一格上一条仍然有效的读数（来自某次登记）。"""

    inspection_id: int
    kind: str
    pitches: frozenset[str]


@dataclass
class AcceptanceState:
    physical_length: int | None
    tune_length: int
    length_match: bool
    layout_usable: bool
    comparison_active: bool
    pause_reasons: list[str]
    # 全部在实物格数范围内的有效读数：pos -> readings
    readings: dict[int, list[Reading]]
    conflict_readings: dict[int, list[Reading]]
    conflict_positions: list[int]
    conflict_ranges: list[tuple[int, int]]
    uninspected_ranges: list[tuple[int, int]]
    inspected_count: int
    coverage_complete: bool
    clean_observed: dict[int, frozenset[str]]
    outside_positions: list[int]
    missing: list[tuple[int, str]]
    extra: list[tuple[int, str]]
    missing_grouped: list[tuple[int, list[str]]]
    extra_grouped: list[tuple[int, list[str]]]
    compared_clean_cells: int
    deliverable: bool
    blockers: list[str]


def merge_ranges(positions: list[int] | set[int]) -> list[tuple[int, int]]:
    """把离散格号合并成连续闭区间列表。"""
    xs = sorted(positions)
    if not xs:
        return []
    ranges: list[tuple[int, int]] = []
    lo = hi = xs[0]
    for x in xs[1:]:
        if x == hi + 1:
            hi = x
        else:
            ranges.append((lo, hi))
            lo = hi = x
    ranges.append((lo, hi))
    return ranges


def complement_ranges(length: int, covered: set[int]) -> list[tuple[int, int]]:
    """求 1..length 中未被 covered 覆盖的连续区间。"""
    uncovered = [p for p in range(1, length + 1) if p not in covered]
    return merge_ranges(uncovered)


def format_ranges(ranges: list[tuple[int, int]]) -> str:
    """[(1,3),(5,5)] -> '1～3、5'。"""
    parts = [f"{a}～{b}" if a != b else str(a) for a, b in ranges]
    return "、".join(parts)


def group_by_pos(
    pairs: list[tuple[int, str]],
) -> list[tuple[int, list[str]]]:
    """把 (pos, pitch) 列表按格分组（入参已排序时组内也有序）。"""
    grouped: list[tuple[int, list[str]]] = []
    for pos, pitch in sorted(pairs):
        if grouped and grouped[-1][0] == pos:
            grouped[-1][1].append(pitch)
        else:
            grouped.append((pos, [pitch]))
    return grouped


def effective_readings(
    inspections: list[Inspection],
) -> dict[int, list[Reading]]:
    """按登记先后回放，得到每格当前仍然有效的读数列表。

    复查按格覆盖区间内此前实测；普通检查追加一条读数。
    """
    active: dict[int, list[Reading]] = {}
    for ins in sorted(inspections, key=lambda x: x.id):
        for pos in range(ins.start, ins.end + 1):
            reading = Reading(
                inspection_id=ins.id,
                kind=ins.kind if ins.kind in (CHECK, RECHECK) else CHECK,
                pitches=frozenset(ins.holes.get(pos, frozenset())),
            )
            if ins.kind == RECHECK:
                active[pos] = [reading]
            else:
                active.setdefault(pos, []).append(reading)
    return active


def conflict_cells(
    readings: Mapping[int, list[Reading]],
) -> dict[int, list[Reading]]:
    """读数集合不止一种的格 = 待复查格，值为该格全部有效读数。"""
    out: dict[int, list[Reading]] = {}
    for pos, rs in readings.items():
        if len({r.pitches for r in rs}) > 1:
            out[pos] = rs
    return out


def compare_to_layout(
    expected_holes: set[tuple[int, str]],
    clean_observed: Mapping[int, frozenset[str]],
) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """只对照已查且无冲突的格，返回 (漏打, 多打)，均已排序。"""
    expected_by_pos: dict[int, set[str]] = {}
    for pos, pitch in expected_holes:
        expected_by_pos.setdefault(pos, set()).add(pitch)

    missing: list[tuple[int, str]] = []
    extra: list[tuple[int, str]] = []
    for pos, observed in clean_observed.items():
        expected = expected_by_pos.get(pos, set())
        for pitch in sorted(expected - set(observed)):
            missing.append((pos, pitch))
        for pitch in sorted(set(observed) - expected):
            extra.append((pos, pitch))
    missing.sort()
    extra.sort()
    return missing, extra


def evaluate(
    *,
    physical_length: int | None,
    tune_length: int,
    layout_usable: bool,
    expected_holes: set[tuple[int, str]] | None,
    inspections: list[Inspection],
) -> AcceptanceState:
    """汇总验收状态：覆盖、冲突、对照结果与可交付判定。"""
    all_readings = effective_readings(inspections)

    if physical_length is not None:
        readings = {
            p: rs for p, rs in all_readings.items() if 1 <= p <= physical_length
        }
        outside_positions = sorted(
            p for p in all_readings if not (1 <= p <= physical_length)
        )
        uninspected = complement_ranges(
            physical_length, set(readings.keys())
        )
        inspected_count = len(readings)
        coverage_complete = not uninspected
    else:
        readings = {}
        outside_positions = sorted(all_readings)
        uninspected = []
        inspected_count = 0
        coverage_complete = False

    conflicts = conflict_cells(readings)
    conflict_positions = sorted(conflicts)
    conflict_ranges = merge_ranges(conflict_positions)

    clean_observed = {
        pos: rs[0].pitches
        for pos, rs in readings.items()
        if pos not in conflicts and rs
    }

    length_match = (
        physical_length is not None and physical_length == tune_length
    )

    pause_reasons: list[str] = []
    if physical_length is None:
        pause_reasons.append("尚未填写实物总格数")
    elif not length_match:
        pause_reasons.append(
            f"曲目档案格数（{tune_length}）与实物总格数"
            f"（{physical_length}）不符"
        )
    if not layout_usable:
        pause_reasons.append("当前没有可用于对照的有效排样（未排样、无解或已过期）")

    comparison_active = length_match and layout_usable
    if comparison_active and expected_holes is not None:
        missing, extra = compare_to_layout(expected_holes, clean_observed)
    else:
        missing, extra = [], []

    blockers: list[str] = []
    if comparison_active:
        if uninspected:
            blockers.append(
                "还有未查范围：" + format_ranges(uninspected)
            )
        if conflict_positions:
            blockers.append(
                "以下格读数有出入、待复查："
                + format_ranges(conflict_ranges)
            )
        if missing:
            blockers.append(f"无冲突已查格中发现 {len(missing)} 个漏打孔")
        if extra:
            blockers.append(f"无冲突已查格中发现 {len(extra)} 个多打孔")

    deliverable = comparison_active and not blockers

    return AcceptanceState(
        physical_length=physical_length,
        tune_length=tune_length,
        length_match=length_match,
        layout_usable=layout_usable,
        comparison_active=comparison_active,
        pause_reasons=pause_reasons,
        readings=readings,
        conflict_readings=conflicts,
        conflict_positions=conflict_positions,
        conflict_ranges=conflict_ranges,
        uninspected_ranges=uninspected,
        inspected_count=inspected_count,
        coverage_complete=coverage_complete,
        clean_observed=clean_observed,
        outside_positions=outside_positions,
        missing=missing,
        extra=extra,
        missing_grouped=group_by_pos(missing),
        extra_grouped=group_by_pos(extra),
        compared_clean_cells=len(clean_observed),
        deliverable=deliverable,
        blockers=blockers,
    )
