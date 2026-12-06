"""台本ライブラリ: 一覧（映画名）と、確かめてから 1 本だけ削除。一括削除はしない。"""
import json
import time

import pytest

QtWidgets = pytest.importorskip("PySide6.QtWidgets")

from cinemavibe import datastore, generator  # noqa: E402


@pytest.fixture(scope="module")
def app():
    from PySide6.QtWidgets import QApplication

    return QApplication.instance() or QApplication([])


def _put(name, movie, iso=None, created="2026-12-01T10:00:00"):
    p = datastore.path("library") / f"{name}.cinemavibe.json"
    p.write_text(json.dumps({"movie": {"file": movie, "iso_title": iso}, "created": created, "events": []}),
                 encoding="utf-8")
    return p


def test_list_and_delete_one(app):
    a = _put("b_movie_1111", "B の映画.mkv")
    b = _put("a_movie_2222", "A の映画.iso", iso="Title 1")
    (datastore.path("library") / "broken.cinemavibe.json").write_text("{壊れている", encoding="utf-8")
    items = generator.list_library()
    assert [it["movie"] for it in items] == ["A の映画.iso ／ Title 1", "B の映画.mkv", "broken"]
    generator.delete_from_library(a)
    assert not a.exists() and b.exists()
    assert [it["movie"] for it in generator.list_library()] == ["A の映画.iso ／ Title 1", "broken"]


def test_delete_refuses_files_outside_the_library(tmp_path):
    other = tmp_path / "x.cinemavibe.json"
    other.write_text("{}")
    with pytest.raises(ValueError):
        generator.delete_from_library(other)
    assert other.exists()
    keep = datastore.path("library") / "memo.txt"
    keep.write_text("x")
    with pytest.raises(ValueError):
        generator.delete_from_library(keep)
    assert keep.exists()


def test_dialog_asks_then_deletes_only_the_chosen_one(app, monkeypatch):
    from PySide6.QtWidgets import QAbstractItemView, QMessageBox

    from cinemavibe.ui.dialogs import LibraryDialog

    a = _put("a_1", "A.mp4")
    b = _put("b_2", "B.mp4")
    deleted = []
    dlg = LibraryDialog(None, on_deleted=deleted.append)
    assert [dlg.list.item(i).text().split("　")[0] for i in range(dlg.list.count())] == ["A.mp4", "B.mp4"]
    assert dlg.list.selectionMode() == QAbstractItemView.SingleSelection  # 一括削除はしない
    assert not dlg.btn_delete.isEnabled()  # 選ぶまでは押せない
    dlg.list.setCurrentRow(1)
    assert dlg.btn_delete.isEnabled()
    asked = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: (asked.append(a[2]), QMessageBox.No)[1])
    dlg.btn_delete.click()
    assert asked and "B.mp4" in asked[0] and a.exists() and b.exists() and not deleted  # 「いいえ」なら消さない
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    dlg.btn_delete.click()
    assert a.exists() and not b.exists() and deleted == [b]
    assert dlg.list.count() == 1 and dlg.list.item(0).text().startswith("A.mp4")
    dlg.close()


def test_deleting_the_open_movies_script_from_the_main_window(app, sample, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QPushButton

    from cinemavibe.script_format import Script
    from cinemavibe.ui import dialogs, main_window

    w = main_window.MainWindow()
    assert "台本ライブラリ…" in {b.text() for b in w.findChildren(QPushButton)}
    w.load_movie(sample)
    t0 = time.time()
    while (w.source is None or w.probe is None) and time.time() - t0 < 20:
        app.processEvents()
        time.sleep(0.02)
    path = generator.library_path(w.source)
    Script(events=[], movie={"file": w.source.file_name}).save(path)
    w.set_script(Script.load(path), path)
    assert w.script is not None

    def run(self):
        for i in range(self.list.count()):
            if self.list.item(i).data(0x0100)["path"] == path:
                self.list.setCurrentRow(i)
        self.delete_selected()
        return 0

    monkeypatch.setattr(dialogs.LibraryDialog, "exec", run)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w.show_library()
    assert not path.exists() and w.script is None and w.btn_analyze.isEnabled()  # 台本なしに戻る
    w.close()
