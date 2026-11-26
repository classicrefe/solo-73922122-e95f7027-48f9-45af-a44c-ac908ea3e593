"""验收领域逻辑单测：回放、重叠冲突、复查覆盖、未查范围、对照与交付判定。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import acceptance as ac  # noqa: E402


def I(i, start, end, holes=None, kind=ac.CHECK):
    return ac.Inspection(
        id=i, start=start, end=end, kind=kind,
        holes={p: frozenset(ps) for p, ps in (holes or {}).items()})


def eval_simple(inspections, n=12, tune=None, layout=True, expected=None):
    return ac.evaluate(
        physical_length=n, tune_length=tune or n,
        layout_usable=layout,
        expected_holes=set(expected or []),
        inspections=inspections)


def test_empty_segment_counts_as_inspected():
    st = eval_simple([I(1, 2, 4)])  # 空段
    assert st.inspected_count == 3
    assert sorted(st.readings) == [2, 3, 4]
    assert st.uninspected_ranges == [(1, 1), (5, 12)]
    assert ac.format_ranges(st.uninspected_ranges) == "1、5～12"
    assert st.conflict_positions == []


def test_agreeing_overlap_no_conflict():
    st = eval_simple([
        I(1, 1, 4, {2: ["C4"]}),
        I(2, 2, 4, {2: ["C4"]}),
    ])
    assert st.conflict_positions == []
    assert st.clean_observed[2] == frozenset({"C4"})


def test_disagreeing_overlap_flags_only_diff_cells():
    st = eval_simple([
        I(1, 1, 5, {2: ["C4"]}),
        I(2, 3, 7, {4: ["E4"]}),
    ])
    # 重叠段 3..5：第 4 格第一次读空、第二次读到 E4；3、5 两次都读空，一致
    assert st.conflict_positions == [4]
    assert st.conflict_ranges == [(4, 4)]
    assert {r.inspection_id for r in st.conflict_readings[4]} == {1, 2}
    # 未冲突格仍给出有效读数
    assert st.clean_observed[2] == frozenset({"C4"})
    assert st.clean_observed[3] == frozenset()


def test_recheck_overrides_in_range_keeps_outside():
    st = eval_simple([
        I(1, 1, 8, {2: ["C4"], 5: ["E4"]}),
        I(2, 1, 8, {2: ["D4"], 5: ["F4"]}),
        I(3, 5, 5, {5: ["E4"]}, kind=ac.RECHECK),
    ])
    # 第 5 格被复查覆盖，只剩复查读数；第 2 格在范围外，两条冲突读数照用
    assert st.conflict_positions == [2]
    assert [r.inspection_id for r in st.readings[5]] == [3]
    assert st.clean_observed[5] == frozenset({"E4"})
    assert len(st.readings[2]) == 2


def test_normal_check_after_recheck_can_conflict_again():
    st = eval_simple([
        I(1, 2, 2, {2: ["C4"]}),
        I(2, 2, 2, {2: ["C4"]}, kind=ac.RECHECK),
        I(3, 2, 2, {2: ["D4"]}),
    ])
    assert st.conflict_positions == [2]
    kinds = {(r.inspection_id, r.kind) for r in st.conflict_readings[2]}
    assert kinds == {(2, ac.RECHECK), (3, ac.CHECK)}


def test_full_coverage_consistent_exact_layout_is_deliverable():
    expected = {(1, "C4"), (3, "E4"), (5, "G4")}
    st = eval_simple([
        I(1, 1, 6, {1: ["C4"], 3: ["E4"], 5: ["G4"]}),
    ], n=6, expected=expected)
    assert st.coverage_complete
    assert st.comparison_active
    assert st.missing == [] and st.extra == []
    assert st.deliverable and st.blockers == []


def test_missing_and_extra_on_clean_cells():
    expected = {(1, "C4"), (3, "E4"), (5, "G4")}
    st = eval_simple([
        # 第 5 格读成 F#4（应为 G4），第 6 格多一个 D4
        I(1, 1, 6, {1: ["C4"], 3: ["E4"], 5: ["F#4"], 6: ["D4"]}),
    ], n=6, expected=expected)
    assert not st.deliverable
    assert st.missing == [(5, "G4")]
    assert st.extra == [(5, "F#4"), (6, "D4")]
    assert any("漏打" in b for b in st.blockers)
    assert any("多打" in b for b in st.blockers)


def test_conflict_and_uninspected_cells_excluded_from_compare():
    expected = {(2, "C4"), (9, "G4")}
    st = eval_simple([
        I(1, 1, 4, {2: ["C4"]}),
        I(2, 2, 4, {2: ["D4"]}),   # 第 2 格冲突
        # 9 未查
    ], n=10, expected=expected)
    assert st.conflict_positions == [2]
    # 冲突格 2 与未查格 9 都不参与对照 -> 没有漏打误报
    assert st.missing == [] and st.extra == []
    assert not st.deliverable
    assert any("未查范围" in b for b in st.blockers)
    assert any("待复查" in b for b in st.blockers)


def test_length_mismatch_pauses_comparison_but_keeps_state():
    st = ac.evaluate(
        physical_length=7, tune_length=6, layout_usable=True,
        expected_holes={(1, "C4")}, inspections=[I(1, 1, 7, {1: ["C4"]})])
    assert not st.length_match
    assert not st.comparison_active
    assert st.missing == [] and st.extra == []
    assert not st.deliverable
    assert any("不符" in r for r in st.pause_reasons)
    # 实测回放/覆盖结论仍然给出
    assert st.coverage_complete


def test_no_layout_pauses():
    st = ac.evaluate(
        physical_length=6, tune_length=6, layout_usable=False,
        expected_holes=None, inspections=[I(1, 1, 6)])
    assert st.comparison_active is False
    assert any("有效排样" in r for r in st.pause_reasons)
    assert not st.deliverable


def test_physical_unknown_pauses():
    st = ac.evaluate(
        physical_length=None, tune_length=6, layout_usable=True,
        expected_holes=set(), inspections=[])
    assert st.comparison_active is False
    assert any("尚未填写实物总格数" in r for r in st.pause_reasons)


def test_recheck_full_range_rebases_after_rescore():
    """改谱后整段复查按新读数覆盖旧实测，相符后可重新交付。"""
    old = {(1, "C4"), (3, "E4")}
    new = {(1, "C4"), (3, "F4")}
    ins = [I(1, 1, 4, {1: ["C4"], 3: ["E4"]})]
    st1 = eval_simple(ins, n=4, expected=old)
    assert st1.deliverable
    # 改谱 -> 排样要求变化，旧实测出现漏/多
    st2 = eval_simple(ins, n=4, expected=new)
    assert st2.missing == [(3, "F4")]
    assert st2.extra == [(3, "E4")]
    # 整段复查报新谱的孔 -> 覆盖旧读数 -> 重新可交付
    ins.append(I(2, 1, 4, {1: ["C4"], 3: ["F4"]}, kind=ac.RECHECK))
    st3 = eval_simple(ins, n=4, expected=new)
    assert st3.conflict_positions == []
    assert st3.deliverable


def test_merge_and_format_ranges():
    assert ac.merge_ranges([1, 2, 3, 7, 9, 10]) == [(1, 3), (7, 7), (9, 10)]
    assert ac.format_ranges([(1, 1), (4, 6)]) == "1、4～6"
    assert ac.merge_ranges([]) == []
