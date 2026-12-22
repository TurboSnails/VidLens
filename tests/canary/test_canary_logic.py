"""巡检辅助逻辑的离线测试（不联网，默认运行）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.canary import test_canary as canary
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    DownloadedMedia,
    Frame,
    Platform,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
    VideoMeta,
)

pytest_plugins = ["pytester"]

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


# ── 一轮巡检只下载一次 YouTube 样例 ───────────────────────────────────
# 在进程内另起一轮 pytest，跑真实的两个 YouTube 用例，下载、转写、抽帧换成假实现
class _FakeSource:
    resolved = 0
    downloaded = 0

    def __init__(self, settings: Settings) -> None:
        pass

    def resolve(self, link: object) -> VideoMeta:
        _FakeSource.resolved += 1
        return VideoMeta(
            url=canary.YOUTUBE_URL, platform=Platform.YOUTUBE, title="样例", duration_s=19
        )

    def download(
        self, meta: VideoMeta, dest: Path, progress: object, token: object
    ) -> DownloadedMedia:
        _FakeSource.downloaded += 1
        dest.mkdir(parents=True, exist_ok=True)
        video, subtitle = dest / "video.mp4", dest / "video.en.vtt"
        video.write_bytes(b"video")
        subtitle.write_text("WEBVTT")
        return DownloadedMedia(video_path=video, subtitle_paths=[subtitle])


class _FakeTranscriber:
    def __init__(self, settings: Settings) -> None:
        pass

    def transcribe(self, media: DownloadedMedia, progress: object, token: object) -> Transcript:
        assert media.video_path.is_file()
        source = TranscriptSource.SUBTITLE if media.subtitle_paths else TranscriptSource.ASR
        segment = TranscriptSegment(start=0, end=1, text="elephant")
        return Transcript(source=source, segments=[segment])


class _FakeExtractor:
    def __init__(self, settings: Settings) -> None:
        pass

    def extract(
        self, video: Path, out: Path, duration: float, progress: object, token: object
    ) -> list[Frame]:
        out.mkdir(parents=True, exist_ok=True)
        (out / "F01.jpg").write_bytes(b"jpg")
        return [Frame(id="F01", t=0, path="frames/F01.jpg")]


def _run_youtube_cases(pytester: pytest.Pytester, keyword: str = "youtube") -> pytest.RunResult:
    pytester.makepyfile(test_inner="from tests.canary.test_canary import *")
    return pytester.runpytest_inprocess("-v", "-rs", "-k", keyword, "-p", "no:cacheprovider")


@pytest.fixture
def _fake_media(monkeypatch: pytest.MonkeyPatch) -> None:
    _FakeSource.resolved = _FakeSource.downloaded = 0
    monkeypatch.setattr(canary, "YtDlpSource", _FakeSource)
    monkeypatch.setattr(canary, "MediaTranscriber", _FakeTranscriber)
    monkeypatch.setattr(canary, "FfmpegFrameExtractor", _FakeExtractor)


@pytest.mark.usefixtures("_fake_media")
def test_youtube_cases_share_one_download(pytester: pytest.Pytester) -> None:
    _run_youtube_cases(pytester).assert_outcomes(passed=2)
    assert (_FakeSource.resolved, _FakeSource.downloaded) == (1, 1)


@pytest.mark.usefixtures("_fake_media")
@pytest.mark.parametrize("keyword", ["subtitles", "speech"])
def test_youtube_case_works_alone(pytester: pytest.Pytester, keyword: str) -> None:
    _run_youtube_cases(pytester, keyword).assert_outcomes(passed=1)
    assert _FakeSource.downloaded == 1


@pytest.mark.parametrize(("strict", "outcome"), [("0", "skipped"), ("1", "errors")])
def test_youtube_bot_check_tries_three_times_per_run(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, strict: str, outcome: str
) -> None:
    """人机验证时两个用例结果相同，总共只尝试 3 次。"""
    monkeypatch.setenv("VIDLENS_CANARY_STRICT_YOUTUBE", strict)
    result = _run_youtube_cases(pytester)
    result.assert_outcomes(**{outcome: 2})
    result.stdout.fnmatch_lines(["*连续 3 次人机验证*"])
    assert _AlwaysBotChecked.calls == 3


# ── B 站限流（add-bilibili）──────────────────────────────────────────
RATE_LIMITED = VidLensError(
    ErrorCode.DOWNLOAD_FAILED, "平台提示请求太频繁（被限流），请过几分钟再重试。"
)


class _AlwaysRateLimited:
    calls = 0

    def __init__(self, settings: Settings) -> None:
        pass

    def resolve(self, link: object) -> object:
        _AlwaysRateLimited.calls += 1
        raise RATE_LIMITED


@pytest.fixture
def _rate_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    _AlwaysRateLimited.calls = 0
    monkeypatch.setattr(canary, "YtDlpSource", _AlwaysRateLimited)
    monkeypatch.setattr(canary, "RATE_LIMIT_WAITS_S", [0, 0, 0])


@pytest.mark.usefixtures("_rate_limited")
def test_bilibili_rate_limit_skips_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI（数据中心 IP）上 B 站限流重试后仍失败：记为跳过。"""
    monkeypatch.delenv("VIDLENS_CANARY_STRICT_BILIBILI", raising=False)
    with pytest.raises(pytest.skip.Exception, match="限流"):
        canary._bilibili_download(Settings(data_dir=tmp_path), tmp_path / "bili")
    assert _AlwaysRateLimited.calls == 3


@pytest.mark.usefixtures("_rate_limited")
def test_bilibili_rate_limit_fails_in_strict_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """本机巡检设置 VIDLENS_CANARY_STRICT_BILIBILI=1：限流重试后仍失败要算失败。"""
    monkeypatch.setenv("VIDLENS_CANARY_STRICT_BILIBILI", "1")
    with pytest.raises(pytest.fail.Exception, match="限流"):
        canary._bilibili_download(Settings(data_dir=tmp_path), tmp_path / "bili")
    assert _AlwaysRateLimited.calls == 3


def test_bilibili_other_errors_not_skipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """限流以外的错误（如视频失效）照常失败，不被当成限流跳过。"""
    gone = VidLensError(ErrorCode.VIDEO_UNAVAILABLE, "该视频可能已被删除，或在当前地区不可观看。")

    class _Gone:
        def __init__(self, settings: Settings) -> None:
            pass

        def resolve(self, link: object) -> object:
            raise gone

    monkeypatch.setattr(canary, "YtDlpSource", _Gone)
    monkeypatch.delenv("VIDLENS_CANARY_STRICT_BILIBILI", raising=False)
    with pytest.raises(VidLensError) as exc_info:
        canary._bilibili_download(Settings(data_dir=tmp_path), tmp_path / "bili")
    assert exc_info.value is gone
