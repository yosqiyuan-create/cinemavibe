import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """テストごとに空のデータフォルダを使う（利用者の本物のデータには触らない）。"""
    d = tmp_path / "data"
    monkeypatch.setenv("CINEMAVIBE_DATA", str(d))
    from cinemavibe import datastore

    datastore.ensure_data_dir()
    return d


@pytest.fixture(scope="session")
def sample(tmp_path_factory):
    from make_sample import main

    out = str(tmp_path_factory.mktemp("m") / "sample.mp4")
    main(out)
    return out


@pytest.fixture(scope="session")
def vision_sample(tmp_path_factory):
    from make_vision_sample import main

    out = str(tmp_path_factory.mktemp("v") / "sample_vision.mp4")
    main(out)
    return out


@pytest.fixture(autouse=True)
def no_real_suit_connection(monkeypatch):
    """テストでは本物の振動スーツ・Bluetooth に自動でつなぎに行かない（つなげない、として扱う）。"""
    from cinemavibe import senders

    def refuse(kind):
        raise ConnectionError("テストではつながない")

    monkeypatch.setattr(senders, "connect", refuse)


@pytest.fixture(scope="session")
def sync_late_sample(tmp_path_factory):
    """閃光と爆音が 6 回。音が映像より 0.25 秒遅いファイル。"""
    from make_sync_sample import main

    return main(str(tmp_path_factory.mktemp("s") / "sync_late.mp4"), 0.25)


@pytest.fixture(scope="session")
def pgs_sample(tmp_path_factory):
    """Blu-ray の画像字幕（PGS）入りの mkv。"""
    from make_bitmap_sub_sample import main

    return main(str(tmp_path_factory.mktemp("b") / "pgs.mkv"), "pgs")


@pytest.fixture(scope="session")
def dvdsub_sample(tmp_path_factory):
    """DVD の画像字幕（VobSub / dvd_subtitle）入りの mkv。"""
    from make_bitmap_sub_sample import main

    return main(str(tmp_path_factory.mktemp("b") / "dvd.mkv"), "dvd")


@pytest.fixture(scope="session")
def title_then_action_sample(tmp_path_factory):
    """0〜5 秒は止まった絵（タイトル）のまま 3 秒に大きな音、5 秒からは映像が動き、6〜7 秒に銃声。"""
    from make_still_sample import main

    return main(str(tmp_path_factory.mktemp("t") / "title_then_action.mp4"), moving_from=5.0)
