"""巡检辅助逻辑的离线测试（不联网，默认运行）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.canary import test_canary as canary
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError

BOT_CHECK = VidLensError(ErrorCode.LOGIN_REQUIRED, "YouTube 触发了人机验证（反爬限制），请稍后重试")


class _AlwaysBotChecked:
    calls = 0

    def __init__(self, settings: Settings) -> None:
        pass

    def resolve(self, link: object) -> object:
        _AlwaysBotChecked.calls += 1
        raise BOT_CHECK


@pytest.fixture(autouse=True)
def _patch(monkeypatch: pytest.MonkeyPatch) -> None:
    _AlwaysBotChecked.calls = 0
    monkeypatch.setattr(canary, "YtDlpSource", _AlwaysBotChecked)
    monkeypatch.setattr(canary, "BOT_CHECK_WAITS_S", [0, 0, 0])


def test_bot_check_skips_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VIDLENS_CANARY_STRICT_YOUTUBE", raising=False)
    with pytest.raises(pytest.skip.Exception):
        canary._youtube_download(Settings(data_dir=tmp_path), tmp_path / "yt")
    assert _AlwaysBotChecked.calls == 3


def test_bot_check_fails_in_strict_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """本机巡检设置 VIDLENS_CANARY_STRICT_YOUTUBE=1：人机验证重试后仍失败要算失败。"""
    monkeypatch.setenv("VIDLENS_CANARY_STRICT_YOUTUBE", "1")
    with pytest.raises(pytest.fail.Exception, match="人机验证"):
        canary._youtube_download(Settings(data_dir=tmp_path), tmp_path / "yt")
    assert _AlwaysBotChecked.calls == 3
