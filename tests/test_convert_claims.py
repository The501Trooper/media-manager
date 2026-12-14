from pathlib import Path

import pytest

from media_manager import paths
from media_manager.convert import claims


@pytest.fixture(autouse=True)
def claims_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CLAIMS", tmp_path / "claims")


def test_key_folds_case_and_fullwidth():
    assert claims.key("Show ｜ A.mp4") == claims.key("show | a.MP4")


def test_take_is_exclusive_and_give_back_frees():
    first = claims.take(Path("X.mp4"))
    assert first is not None and claims.take(Path("x.mp4")) is None
    claims.give_back(first)
    again = claims.take(Path("X.mp4"))
    assert again is not None
    claims.give_back(again)
    assert not list(paths.CLAIMS.iterdir())
