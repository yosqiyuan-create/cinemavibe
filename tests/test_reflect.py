"""相談記録の「決まった条件」→ 共通パターン集への受け渡し（未反映の一覧・書き出し・反映済みの印）。"""
from cinemavibe import datastore, records


def test_pending_export_and_mark():
    a = records.add_consultation("cid-a", "jp.mkv", "ガリミムスの群れ", "群れは左から右へ流す\n強さは控えめ",
                                 ["jp_gallimimus_herd"], "jurassic_park", "2026.12.03-2", movie="ジュラシック・パーク")
    records.add_consultation("cid-b", "ex.mkv", "首が回る", "", [], "exorcist", "2026.12.03-2")  # 条件なし → 対象外
    c = records.add_consultation("cid-c", "zb.mkv", "バリケード", "破れる瞬間は全体に最大", [], "zombie", "2026.12.03-2")
    pend = records.pending_consultations()
    assert [r["id"] for r in pend] == [a["id"], c["id"]]

    path = records.export_pending()
    text = path.read_text(encoding="utf-8")
    assert path.parent == datastore.data_dir() / "exports"
    for s in ("ジュラシック・パーク", "ガリミムスの群れ", "群れは左から右へ流す", "強さは控えめ", "jp_gallimimus_herd",
              "zb.mkv", "破れる瞬間は全体に最大", "Muse"):
        assert s in text

    assert records.mark_reflected([a["id"]], True, "2026.12.04-1") == 1
    assert [r["id"] for r in records.pending_consultations()] == [c["id"]]
    done = [r for r in records.consultation_records(include_reflected=True) if r.get("reflected")]
    assert done[0]["reflected_patterns_version"] == "2026.12.04-1"
    records.mark_reflected([a["id"]], False)
    assert len(records.pending_consultations()) == 2


def test_old_records_without_id_get_one():
    d = datastore.load("consultations.json")
    d["records"].append({"movie_id": "old", "file": "old.mp4", "date": "2026-12-01T10:00:00",
                         "highlights": "", "conditions": "古い条件", "patterns_changed": []})
    datastore.save("consultations.json", d)
    pend = records.pending_consultations()
    assert len(pend) == 1 and pend[0]["id"]
    assert records.mark_reflected([pend[0]["id"]]) == 1
    assert records.pending_consultations() == []
    # 相談済みかどうかの判定（変換の前提）は反映済みでも変わらない
    assert records.find_consultation("old", "old.mp4")


def test_reflect_dialog(qapp_offscreen=None):
    import os
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    from cinemavibe.ui.dialogs import ReflectDialog

    r = records.add_consultation("cid", "m.mkv", "見せ場", "条件", ["p1"], "general", "v", movie="映画")
    dlg = ReflectDialog(None)
    assert dlg.table.rowCount() == 1 and dlg.table.item(0, 5).text() == "条件"
    path = records.export_pending(dlg.recs)
    assert path.exists()
    records.mark_reflected([r["id"]])
    dlg.reload()
    assert dlg.table.rowCount() == 0 and not dlg.btn_export.isEnabled()
    dlg.show_done.setChecked(True)
    assert dlg.table.rowCount() == 1 and dlg.table.item(0, 0).text() == "反映済み"
    dlg.close()
    assert app
