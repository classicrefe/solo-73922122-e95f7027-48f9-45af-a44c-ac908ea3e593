"""Flask 路由级自测：建曲、录谱、补记、重排、无解收起旧排样、恢复。"""
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

_fd, DB = tempfile.mkstemp(suffix=".db")
os.close(_fd)
os.environ["MUSICBOX_DB"] = DB

import app as m  # noqa: E402
import pytest  # noqa: E402


@pytest.fixture()
def client():
    if os.path.exists(DB):
        os.remove(DB)
    m.init_db(seed=False)
    m.app.config.update(TESTING=True)
    with m.app.test_client() as c:
        yield c


def create_tune(client, **kw):
    data = {"name": "测试曲", "strip_length": "12", "min_spacing": "2"}
    data.update(kw)
    resp = client.post("/tunes", data=data)
    assert resp.status_code == 302
    return int(resp.headers["Location"].rstrip("/").split("/")[-1])


def save_groups(client, tid, text):
    return client.post(f"/tune/{tid}/groups", data={"groups_text": text},
                       follow_redirects=True)


def test_create_save_solve_flow(client):
    tid = create_tune(client)
    resp = save_groups(client, tid, "2: C4\n5: G4 E4")
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert "重排成功" in page
    assert "总挪动格数" in page
    # 还要打的孔：2:C4、5:G4、5:E4
    assert "还要打的孔（3 个）" in page
    assert "第 2 格：C4" in page
    assert "第 5 格：E4、G4" in page or "第 5 格：G4、E4" in page


def test_punch_record_and_reuse(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4\n5: G4")
    resp = client.post(f"/tune/{tid}/punches",
                       data={"punches_text": "2 C4"}, follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert "沿用的已打孔（1 个）" in page
    assert "还要打的孔（1 个）" in page
    # 打孔记录已入库
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM punches WHERE tune_id=?", (tid,)).fetchone()[0]
    conn.close()
    assert n == 1


def test_duplicate_punch_ignored(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4")
    client.post(f"/tune/{tid}/punches", data={"punches_text": "2 C4"})
    client.post(f"/tune/{tid}/punches", data={"punches_text": "2 C4"})
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM punches WHERE tune_id=?", (tid,)).fetchone()[0]
    conn.close()
    assert n == 1


def test_infeasible_collapses_old_solution_keeps_punches(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4")
    # 先得到一个可行排样
    page = client.get(f"/tune/{tid}").get_data(as_text=True)
    assert "总挪动格数" in page
    # 补记一个任何组都够不着的孔 → 无解
    resp = client.post(f"/tune/{tid}/punches",
                       data={"punches_text": "11 C4"}, follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert "无解" in page
    assert "旧排样" in page and "<details" in page  # 旧排样被收起
    assert "勿照此打孔" in page
    # 打孔记录保留
    assert "11" in page and "C4" in page
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM punches WHERE tune_id=?", (tid,)).fetchone()[0]
    conn.close()
    assert n == 1


def test_delete_bad_punch_recovers_solution(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4")
    client.post(f"/tune/{tid}/punches", data={"punches_text": "11 C4"})
    page = client.get(f"/tune/{tid}").get_data(as_text=True)
    assert "无解" in page
    conn = sqlite3.connect(DB)
    pid = conn.execute(
        "SELECT id FROM punches WHERE tune_id=? AND pos=11", (tid,)).fetchone()[0]
    conn.close()
    resp = client.post(f"/tune/{tid}/punches/{pid}/delete", follow_redirects=True)
    page = resp.get_data(as_text=True)
    assert "总挪动格数" in page  # 删除误记孔后自动重排成功


def test_group_limit_16(client):
    tid = create_tune(client, strip_length="60")
    text = "\n".join(f"{3 * i + 1}: C4" for i in range(17))
    resp = save_groups(client, tid, text)
    assert "1～16" in resp.get_data(as_text=True)


def test_groups_must_be_increasing(client):
    tid = create_tune(client)
    resp = save_groups(client, tid, "5: C4\n3: G4")
    assert "严格递增" in resp.get_data(as_text=True)


def test_group_pos_out_of_strip(client):
    tid = create_tune(client)
    resp = save_groups(client, tid, "2: C4\n99: G4")
    assert "超出纸带范围" in resp.get_data(as_text=True)


def test_punch_out_of_strip_rejected(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4")
    resp = client.post(f"/tune/{tid}/punches",
                       data={"punches_text": "99 C4"}, follow_redirects=True)
    assert "超出纸带范围" in resp.get_data(as_text=True)


def test_pitch_normalization(client):
    tid = create_tune(client)
    resp = save_groups(client, tid, "2: c4 Bb3\n5: 60")
    page = resp.get_data(as_text=True)
    assert "C4" in page and "A#3" in page and "60" in page


def test_meta_update_triggers_resolve(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4\n3: C4\n4: C4")  # 孔距 2 下可挪成 (1,3,5)
    page = client.get(f"/tune/{tid}").get_data(as_text=True)
    assert "总挪动格数" in page
    # 把孔距改成 3 → 三组同音 ±1 挪不出两两 ≥3 → 自动重排得无解
    resp = client.post(f"/tune/{tid}/meta",
                       data={"name": "测试曲", "strip_length": "12",
                             "min_spacing": "3"},
                       follow_redirects=True)
    assert "无解" in resp.get_data(as_text=True)


def test_manual_solve_button(client):
    tid = create_tune(client)
    save_groups(client, tid, "2: C4")
    resp = client.post(f"/tune/{tid}/solve", follow_redirects=True)
    assert "重排完成" in resp.get_data(as_text=True)


def test_index_lists_tune(client):
    tid = create_tune(client, name="我的曲子")
    save_groups(client, tid, "2: C4")
    page = client.get("/").get_data(as_text=True)
    assert "我的曲子" in page


# ------------------------------------------------------------ 分段验收

def set_physical(client, tid, n):
    return client.post(f"/tune/{tid}/acceptance/physical",
                       data={"physical_length": str(n)},
                       follow_redirects=True)


def inspect(client, tid, start, end, text="", kind="check"):
    return client.post(f"/tune/{tid}/inspections", data={
        "kind": kind, "start_pos": str(start), "end_pos": str(end),
        "holes_text": text,
    }, follow_redirects=True)


def acc_list(page, list_id):
    """提取验收对照里某个 <ul id=...> 的内部文本，避免与④的打孔清单混淆。"""
    import re
    m = re.search(rf'id="{list_id}"[^>]*>(.*?)</ul>', page, re.S)
    assert m, f"缺少列表 {list_id}"
    return re.sub(r"<[^>]+>", "", m.group(1))


def deliverable_tune(client, length="6"):
    """建一个 6 格、排样落在 1/3/5 的曲，并填好相符实物格数。"""
    tid = create_tune(client, strip_length=length)
    save_groups(client, tid, "1: C4\n3: E4\n5: G4")
    set_physical(client, tid, int(length))
    return tid


def test_physical_length_required_before_inspection(client):
    tid = create_tune(client)
    resp = inspect(client, tid, 1, 3, "1 C4")
    assert "请先填写实物总格数" in resp.get_data(as_text=True)
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM inspections WHERE tune_id=?",
                     (tid,)).fetchone()[0]
    conn.close()
    assert n == 0


def test_empty_segment_saved_and_uninspected_ranges_listed(client):
    tid = create_tune(client, strip_length="12")
    set_physical(client, tid, 12)
    page = inspect(client, tid, 2, 4, "")
    text = page.get_data(as_text=True)
    assert "空段" in text
    assert "1、5～12" in text  # 未查范围
    assert "已查 <strong>3</strong> / 12 格" in text
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM inspections WHERE tune_id=?",
                     (tid,)).fetchone()[0]
    conn.close()
    assert n == 1  # 空文本也真的存了一条登记


def test_segment_hole_must_lie_inside_range(client):
    tid = create_tune(client, strip_length="12")
    set_physical(client, tid, 12)
    resp = inspect(client, tid, 2, 4, "5 C4")
    assert "不在本次登记的第 2～4 格范围内" in resp.get_data(as_text=True)


def test_overlapping_checks_disagree_flags_pending_cells(client):
    tid = create_tune(client, strip_length="12")
    set_physical(client, tid, 12)
    inspect(client, tid, 1, 5, "2 C4")
    page = inspect(client, tid, 3, 7, "4 E4").get_data(as_text=True)
    # 重叠段 3..5 中只有第 4 格读数不一致
    assert "待复查" in page
    assert 'class="conflict-pos">第 4 格' in page
    assert 'class="conflict-pos">第 3 格' not in page
    # 两次登记的读数都列在该格上
    assert "普通检查" in page and "空（未报孔）" in page
    #  union 1..7 已查，未查 8..12
    assert "8～12" in page


def test_agreeing_overlap_shows_no_conflict(client):
    tid = create_tune(client, strip_length="6")
    set_physical(client, tid, 6)
    inspect(client, tid, 1, 4, "2 C4")
    page = inspect(client, tid, 2, 4, "2 C4").get_data(as_text=True)
    assert "读数一致，没有待复查格" in page
    assert "conflict-pos" not in page


def test_recheck_overrides_range_but_keeps_outside_records(client):
    tid = create_tune(client, strip_length="10")
    set_physical(client, tid, 10)
    inspect(client, tid, 1, 8, "2 C4\n5 E4")
    inspect(client, tid, 1, 8, "2 D4\n5 F4")
    page = inspect(client, tid, 5, 5, "5 E4", kind="recheck")
    text = page.get_data(as_text=True)
    # 范围内第 5 格被复查覆盖 -> 不再是冲突格
    assert 'class="conflict-pos">第 5 格' not in text
    # 范围外第 2 格两次普通检查仍冲突 -> 照旧标出
    assert 'class="conflict-pos">第 2 格' in text
    # 三条实测都还在（实测单独保存，覆盖只作用于有效读数）
    conn = sqlite3.connect(DB)
    n = conn.execute("SELECT COUNT(*) FROM inspections WHERE tune_id=?",
                     (tid,)).fetchone()[0]
    conn.close()
    assert n == 3


def test_normal_check_after_recheck_disagreeing_conflicts_again(client):
    tid = create_tune(client, strip_length="4")
    set_physical(client, tid, 4)
    inspect(client, tid, 2, 2, "2 C4")
    inspect(client, tid, 2, 2, "2 C4", kind="recheck")
    page = inspect(client, tid, 2, 2, "2 D4")
    text = page.get_data(as_text=True)
    assert 'class="conflict-pos">第 2 格' in text
    # 冲突读数里应能看到复查的 C4 与随后普通检查的 D4
    assert "复查" in text and "C4" in text and "D4" in text


def test_full_match_marked_deliverable(client):
    tid = deliverable_tune(client)
    page = inspect(client, tid, 1, 6, "1 C4\n3 E4\n5 G4")
    text = page.get_data(as_text=True)
    assert "✅ 可交付" in text
    assert "整条纸带第 1～6 格均已查完" in text


def test_missing_and_extra_holes_reported_only_on_clean_cells(client):
    tid = deliverable_tune(client)
    page = inspect(client, tid, 1, 6,
                   "1 C4\n3 E4\n5 F#4\n6 D4")
    text = page.get_data(as_text=True)
    missing = acc_list(text, "acc-missing-list")
    extra = acc_list(text, "acc-extra-list")
    assert "第 5 格：G4" in missing       # 漏打
    assert "第 5 格：F#4" in extra        # 多打
    assert "第 6 格：D4" in extra         # 多打
    assert "✅ 可交付" not in text


def test_length_mismatch_pauses_compare_keeps_measurements(client):
    tid = deliverable_tune(client)
    inspect(client, tid, 1, 6, "1 C4\n3 E4\n5 G4")
    # 实物数成 7 格 -> 与曲目 6 格不符
    page = set_physical(client, tid, 7).get_data(as_text=True)
    assert "孔位对照与交付判定已暂停" in page
    assert "不符" in page
    assert "与当前有效排样对照" not in page
    assert "✅ 可交付" not in page
    # 实测保留
    assert "实测登记历史" in page and "1 C4" in page
    # 改回 6 格 -> 立即重新判定为可交付
    page = set_physical(client, tid, 6).get_data(as_text=True)
    assert "✅ 可交付" in page


def test_tune_strip_length_change_to_mismatch_pauses_and_back_resumes(client):
    tid = deliverable_tune(client)
    inspect(client, tid, 1, 6, "1 C4\n3 E4\n5 G4")
    # 改曲目参数格数为 7（实物仍 6）-> 暂停
    resp = client.post(f"/tune/{tid}/meta", data={
        "name": "测试曲", "strip_length": "7", "min_spacing": "2"},
        follow_redirects=True)
    text = resp.get_data(as_text=True)
    assert "孔位对照与交付判定已暂停" in text
    assert "✅ 可交付" not in text
    # 改回 6 -> 自动重排且重新判定可交付
    resp = client.post(f"/tune/{tid}/meta", data={
        "name": "测试曲", "strip_length": "6", "min_spacing": "2"},
        follow_redirects=True)
    assert "✅ 可交付" in resp.get_data(as_text=True)


def test_no_layout_pauses_even_when_strip_fully_inspected(client):
    tid = create_tune(client, strip_length="6")  # 不录谱 -> 无排样
    set_physical(client, tid, 6)
    page = inspect(client, tid, 1, 6, "")  # 整条空段
    text = page.get_data(as_text=True)
    assert "整条纸带均已查过" in text
    assert "孔位对照与交付判定已暂停" in text
    assert "有效排样" in text
    assert "✅ 可交付" not in text


def test_rescore_rejudges_and_full_recheck_restores_delivery(client):
    tid = deliverable_tune(client)
    inspect(client, tid, 1, 6, "1 C4\n3 E4\n5 G4")
    assert "✅ 可交付" in client.get(f"/tune/{tid}").get_data(as_text=True)

    # 改谱：第 3 格 E4 -> F4，保存后自动重排（格数相符、排样仍可行）
    page = save_groups(client, tid, "1: C4\n3: F4\n5: G4").get_data(as_text=True)
    assert "重排成功" in page
    assert "✅ 可交付" not in page
    # 验收对照（不是④的打孔清单）里：新排样漏 F4，旧实测多 E4
    assert "第 3 格：F4" in acc_list(page, "acc-missing-list")
    assert "第 3 格：E4" in acc_list(page, "acc-extra-list")

    # 普通检查整卷报新读数会与旧实测冲突；改用整段复查覆盖
    page = inspect(client, tid, 1, 6, "1 C4\n3 F4\n5 G4", kind="recheck")
    text = page.get_data(as_text=True)
    assert "✅ 可交付" in text
    assert "读数一致，没有待复查格" in text


def test_delete_inspection_recomputes_conflicts(client):
    tid = create_tune(client, strip_length="6")
    set_physical(client, tid, 6)
    inspect(client, tid, 1, 3, "2 C4")
    inspect(client, tid, 1, 3, "2 D4")  # 第 2 格冲突
    conn = sqlite3.connect(DB)
    iid = conn.execute(
        "SELECT id FROM inspections WHERE tune_id=? ORDER BY id DESC LIMIT 1",
        (tid,)).fetchone()[0]
    conn.close()
    page = client.post(f"/tune/{tid}/inspections/{iid}/delete",
                       follow_redirects=True).get_data(as_text=True)
    assert "conflict-pos" not in page
    assert "已删除该次登记" in page
