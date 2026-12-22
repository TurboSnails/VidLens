"""定时巡检：用真实平台验证“解析 → 下载 → 转写 → 抽帧”仍然可用。

默认跳过（network 标记），由 `.github/workflows/canary.yml` 每周定时运行，
也会在 yt-dlp 升级 PR、`sources/` 改动时运行。本机手动运行：

    uv run pytest -m network tests/canary -v -rs

YouTube 对数据中心 IP 常触发人机验证，这种情况记为 skip（结果不确定），
不算平台失效；B 站对数据中心 IP 常返回 412 限流，同样记为 skip。其他任何错误都算失败。
本机巡检设置 VIDLENS_CANARY_STRICT_YOUTUBE=1 与 VIDLENS_CANARY_STRICT_BILIBILI=1，
人机验证或限流重试后仍失败也算失败（见 scripts/canary/）。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.media.transcribe import MediaTranscriber
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ResolvedLink,
    TranscriptSource,
    VideoMeta,
)
from vidlens.sources.ytdlp import YtDlpSource

pytestmark = pytest.mark.network

# YouTube 第一个视频，19 秒，带英文字幕，极少变动
YOUTUBE_URL = "https://www.youtube.com/watch?v=jNQXAC9IVRw"
# X 公开视频推文；任一可用即可，避免单条推文被删造成误报
X_URLS = [
    "https://twitter.com/CAF_Online/status/1349365911120195585",
    "https://twitter.com/DavidToons_/status/1578353380363501568",
]
# 抖音样例：约 19.8 秒公开视频，不使用 cookies
DOUYIN_URL = "https://www.douyin.com/video/6961737553342991651"
# B 站样例：2020 年的多 P 公开视频，取第 2 P（约 97.9 秒），同时验证分 P 选择
BILIBILI_URL = "https://www.bilibili.com/video/BV1bK411W797?p=2"
# 人机验证时每次尝试前的等待秒数（第一次不等）
BOT_CHECK_WAITS_S = [0, 15, 45]
# B 站限流时每次尝试前的等待秒数（第一次不等）
RATE_LIMIT_WAITS_S = [0, 15, 45]


def _noop(fraction: float, message: str) -> None:
    pass


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", whisper_model="tiny")


def _is_bot_check(exc: VidLensError) -> bool:
    return exc.code == ErrorCode.LOGIN_REQUIRED and "人机验证" in exc.message


def _youtube_download(settings: Settings, dest: Path) -> tuple[VideoMeta, DownloadedMedia]:
    """下载 YouTube 样例；人机验证时间隔递增重试，仍失败则 skip（结果不确定）。"""
    source = YtDlpSource(settings)
    last: VidLensError | None = None
    for attempt, wait_s in enumerate(BOT_CHECK_WAITS_S):
        if attempt:
            time.sleep(wait_s)
        try:
            return _resolve_and_download(source, YOUTUBE_URL, Platform.YOUTUBE, dest)
        except VidLensError as exc:
            if not _is_bot_check(exc):
                raise
            last = exc
    assert last is not None
    reason = f"YouTube 连续 {len(BOT_CHECK_WAITS_S)} 次人机验证：{last.message}"
    if os.environ.get("VIDLENS_CANARY_STRICT_YOUTUBE") == "1":
        # 本机巡检（住宅网络）几乎不会连续触发，出现即视为异常
        pytest.fail(reason)
    pytest.skip(f"{reason}（数据中心 IP 常见，结果不确定）")


def _is_rate_limited(exc: VidLensError) -> bool:
    return exc.code == ErrorCode.DOWNLOAD_FAILED and "频繁" in exc.message


def _bilibili_download(settings: Settings, dest: Path) -> tuple[VideoMeta, DownloadedMedia]:
    """下载 B 站样例；限流时间隔递增重试，仍失败则 skip（结果不确定）。"""
    source = YtDlpSource(settings)
    last: VidLensError | None = None
    for attempt, wait_s in enumerate(RATE_LIMIT_WAITS_S):
        if attempt:
            time.sleep(wait_s)
        try:
            return _resolve_and_download(source, BILIBILI_URL, Platform.BILIBILI, dest)
        except VidLensError as exc:
            if not _is_rate_limited(exc):
                raise
            last = exc
    assert last is not None
    reason = f"B 站连续 {len(RATE_LIMIT_WAITS_S)} 次限流：{last.message}"
    if os.environ.get("VIDLENS_CANARY_STRICT_BILIBILI") == "1":
        # 本机巡检（国内住宅网络）不应持续限流，出现即视为异常
        pytest.fail(reason)
    pytest.skip(f"{reason}（B 站对数据中心 IP 常见 412，结果不确定）")


def _resolve_and_download(
    source: YtDlpSource, url: str, platform: Platform, dest: Path
) -> tuple[VideoMeta, DownloadedMedia]:
    meta = source.resolve(ResolvedLink(url=url, platform=platform))
    media = source.download(meta, dest, _noop, CancelToken())
    return meta, media


def _assert_frames(
    settings: Settings, media: DownloadedMedia, meta: VideoMeta, job_dir: Path
) -> None:
    frames = FfmpegFrameExtractor(settings).extract(
        media.video_path, job_dir / "frames", meta.duration_s, _noop, CancelToken()
    )
    assert frames, "没有截出任何关键帧"
    for f in frames:
        assert (job_dir / f.path).is_file(), f"截图文件不存在：{f.path}"


@pytest.fixture(scope="module")
def youtube_sample(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, VideoMeta, DownloadedMedia]:
    """YouTube 样例一轮只解析、下载一次，两个用例共用；返回（任务目录, 元数据, 文件）。

    人机验证后的 skip / fail 也由 pytest 缓存，第二个用例不会再发请求。
    """
    root = tmp_path_factory.mktemp("youtube")
    job_dir = root / "yt"
    meta, media = _youtube_download(_settings(root), job_dir)
    return job_dir, meta, media


def test_youtube_download_subtitles_and_frames(
    tmp_path: Path, youtube_sample: tuple[Path, VideoMeta, DownloadedMedia]
) -> None:
    settings = _settings(tmp_path)
    job_dir, meta, media = youtube_sample

    assert meta.title
    assert meta.duration_s and meta.duration_s > 10
    assert media.video_path.is_file() and media.video_path.stat().st_size > 0
    assert media.subtitle_paths, "没有下载到字幕"

    transcript = MediaTranscriber(settings).transcribe(media, _noop, CancelToken())
    assert transcript.source == TranscriptSource.SUBTITLE
    assert transcript.segments

    _assert_frames(settings, media, meta, job_dir)


@pytest.mark.slow
def test_youtube_speech_recognition(
    tmp_path: Path, youtube_sample: tuple[Path, VideoMeta, DownloadedMedia]
) -> None:
    """不给字幕，强制走 faster-whisper（同时覆盖 PyAV 兼容性）。"""
    settings = _settings(tmp_path)
    _, _, media = youtube_sample

    no_subs = DownloadedMedia(video_path=media.video_path)
    transcript = MediaTranscriber(settings).transcribe(no_subs, _noop, CancelToken())
    assert transcript.source == TranscriptSource.ASR
    assert transcript.segments
    text = " ".join(s.text for s in transcript.segments).lower()
    assert "elephant" in text or "trunk" in text, f"识别结果不含 elephant / trunk：{text!r}"


def test_douyin_download_and_frames(tmp_path: Path) -> None:
    """抖音样例：解析 + 下载 + 抽帧（network 标记，不使用 cookies）。

    Scenario: 短链作品下载成功（canary 验证）
    """
    settings = _settings(tmp_path)
    source = YtDlpSource(settings)
    job_dir = tmp_path / "douyin"
    meta, media = _resolve_and_download(source, DOUYIN_URL, Platform.DOUYIN, job_dir)

    assert meta.title, "应有视频标题"
    assert meta.duration_s is not None and 15 <= meta.duration_s <= 25, (
        f"时长应约 19.8 秒，实际：{meta.duration_s}"
    )
    assert meta.url == DOUYIN_URL, "VideoMeta.url 应为规范化作品页 URL"
    assert media.video_path.is_file() and media.video_path.stat().st_size > 0

    _assert_frames(settings, media, meta, job_dir)


def test_bilibili_part_download_and_frames(tmp_path: Path) -> None:
    """B 站多 P 样例第 2 P：解析 + 下载 + 抽帧（network 标记，不使用 cookies）。

    Scenario: B 站多 P 样例（canary 验证）
    """
    settings = _settings(tmp_path)
    job_dir = tmp_path / "bilibili"
    meta, media = _bilibili_download(settings, job_dir)

    assert meta.title and "p02" in meta.title, f"标题应标明第 2 P，实际：{meta.title}"
    assert meta.duration_s is not None and 90 <= meta.duration_s <= 105, (
        f"第 2 P 时长应约 97.9 秒，实际：{meta.duration_s}"
    )
    assert meta.url == BILIBILI_URL
    assert media.video_path.is_file() and media.video_path.stat().st_size > 0

    _assert_frames(settings, media, meta, job_dir)


def test_x_download_and_frames(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    source = YtDlpSource(settings)
    errors: list[str] = []
    for i, url in enumerate(X_URLS):
        job_dir = tmp_path / f"x{i}"
        try:
            meta, media = _resolve_and_download(source, url, Platform.X, job_dir)
        except VidLensError as exc:
            errors.append(f"{url}: {exc.code} {exc.message}")
            continue
        assert media.video_path.is_file() and media.video_path.stat().st_size > 0
        _assert_frames(settings, media, meta, job_dir)
        return
    pytest.fail("所有 X 样例都失败：\n" + "\n".join(errors))
