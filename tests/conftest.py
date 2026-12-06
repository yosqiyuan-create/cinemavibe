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
