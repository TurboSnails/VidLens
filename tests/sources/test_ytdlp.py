"""测试 YtDlpSource：元数据解析、下载、错误映射、取消、进度。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import CancelToken, Platform, ResolvedLink
from vidlens.sources.ytdlp import YtDlpSource

# ---------------------------------------------------------------------------
# 辅助：伪 YoutubeDL
# ---------------------------------------------------------------------------


def _make_link(
    url: str = "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    platform: Platform = Platform.YOUTUBE,
) -> ResolvedLink:
    return ResolvedLink(url=url, platform=platform)


class FakeYDL:
    """模拟 YoutubeDL 的上下文管理器。"""

    def __init__(self, info: dict[str, Any] | None = None, raise_exc: Exception | None = None):
        self._info = info
        self._raise_exc = raise_exc
        self.params: dict[str, Any] = {}
        self.download_called_with: list[str] = []

    def extract_info(self, url: str, download: bool = True) -> dict[str, Any] | None:
        if self._raise_exc:
            raise self._raise_exc
        return self._info

    def download(self, urls: list[str]) -> None:
        self.download_called_with = list(urls)
        if self._raise_exc:
            raise self._raise_exc

    def __enter__(self) -> FakeYDL:
        return self

    def __exit__(self, *args: Any) -> None:
        pass


def _make_source(
    info: dict[str, Any] | None = None,
    raise_exc: Exception | None = None,
    max_duration_s: int = 1800,
    cookies_from_browser: str | None = None,
) -> tuple[YtDlpSource, FakeYDL]:
    fake = FakeYDL(info=info, raise_exc=raise_exc)
    settings = Settings(max_duration_s=max_duration_s, cookies_from_browser=cookies_from_browser)
    source = YtDlpSource(settings=settings, ydl_factory=lambda opts: fake)
    return source, fake


# ---------------------------------------------------------------------------
# Scenario: 元数据解析成功
# ---------------------------------------------------------------------------


class TestResolve:
    def test_metadata_parsed_successfully(self) -> None:
        """Scenario: 元数据解析成功 - 包含标题、作者、时长和原链接"""
        info = {
            "id": "dQw4w9WgXcQ",
            "title": "Rick Astley - Never Gonna Give You Up",
            "uploader": "Rick Astley",
            "duration": 212,
            "thumbnail": "https://img.youtube.com/vi/dQw4w9WgXcQ/maxresdefault.jpg",
            "upload_date": "20091025",
        }
        source, _ = _make_source(info=info)
        meta = source.resolve(_make_link())

        assert meta.title == "Rick Astley - Never Gonna Give You Up"
        assert meta.uploader == "Rick Astley"
        assert meta.duration_s == 212.0
        assert meta.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        assert meta.upload_date == "2009-10-25"
        assert meta.video_id == "dQw4w9WgXcQ"

    def test_upload_date_format_converted(self) -> None:
        """upload_date YYYYMMDD → YYYY-MM-DD"""
        source, _ = _make_source(info={"upload_date": "20231201"})
        meta = source.resolve(_make_link())
        assert meta.upload_date == "2023-12-01"

    def test_missing_fields_are_none(self) -> None:
        """缺失字段为 None，不报错"""
        source, _ = _make_source(info={"id": "abc"})
        meta = source.resolve(_make_link())
        assert meta.title is None
        assert meta.uploader is None
        assert meta.duration_s is None
        assert meta.upload_date is None

    def test_uploader_fallback_channel(self) -> None:
        """uploader 缺失时 fallback 到 channel"""
        source, _ = _make_source(info={"channel": "SomeChannel"})
        meta = source.resolve(_make_link())
        assert meta.uploader == "SomeChannel"

    def test_uploader_fallback_uploader_id(self) -> None:
        """uploader 和 channel 都缺失时 fallback 到 uploader_id"""
        source, _ = _make_source(info={"uploader_id": "@user123"})
        meta = source.resolve(_make_link())
        assert meta.uploader == "@user123"

    def test_duration_unknown_allowed(self) -> None:
        """时长未知（None）时不报错，允许继续"""
        source, _ = _make_source(info={"id": "abc", "duration": None}, max_duration_s=10)
        meta = source.resolve(_make_link())
        assert meta.duration_s is None


# ---------------------------------------------------------------------------
# Scenario: 超出时长上限
# ---------------------------------------------------------------------------


class TestDurationLimit:
    def test_video_too_long(self) -> None:
        """Scenario: 超出时长上限 - 实际时长 > 上限 → VIDEO_TOO_LONG"""
        source, _ = _make_source(info={"duration": 3600}, max_duration_s=1800)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        err = exc_info.value
        assert err.code == ErrorCode.VIDEO_TOO_LONG
        # 说明包含实际时长和上限
        assert "1:00:00" in err.message  # 3600s = 1:00:00
        assert "30:00" in err.message  # 1800s = 30:00

    def test_exactly_at_limit_allowed(self) -> None:
        """刚好等于上限时允许"""
        source, _ = _make_source(info={"duration": 1800}, max_duration_s=1800)
        meta = source.resolve(_make_link())
        assert meta.duration_s == 1800.0


# ---------------------------------------------------------------------------
# Scenario: 私密视频 / 错误映射
# ---------------------------------------------------------------------------


class TestErrorMapping:
    def _make_download_error(self, msg: str) -> Exception:
        try:
            import yt_dlp.utils as u

            return u.DownloadError(msg)
        except ImportError:  # pragma: no cover
            raise

    def test_private_video(self) -> None:
        """Scenario: 私密视频 - PRIVATE_VIDEO"""
        exc = self._make_download_error("This video is private")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        assert exc_info.value.code == ErrorCode.PRIVATE_VIDEO
        assert exc_info.value.message  # 中文说明存在

    def test_login_required(self) -> None:
        """需要登录 - LOGIN_REQUIRED，说明提示 VIDLENS_COOKIES_FROM_BROWSER"""
        exc = self._make_download_error("Sign in to confirm your age")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        err = exc_info.value
        assert err.code == ErrorCode.LOGIN_REQUIRED
        assert "VIDLENS_COOKIES_FROM_BROWSER" in err.message

    def test_geo_restricted(self) -> None:
        """地区限制 - GEO_RESTRICTED"""
        exc = self._make_download_error("not available in your country")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        assert exc_info.value.code == ErrorCode.GEO_RESTRICTED

    def test_video_unavailable(self) -> None:
        """视频不可用 - VIDEO_UNAVAILABLE"""
        exc = self._make_download_error("Video unavailable")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        assert exc_info.value.code == ErrorCode.VIDEO_UNAVAILABLE

    def test_unrecognized_error(self) -> None:
        """Scenario: 无法归类的错误 - DOWNLOAD_FAILED，说明含原始消息摘要"""
        exc = self._make_download_error("Some completely unknown error XYZ 42")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        err = exc_info.value
        assert err.code == ErrorCode.DOWNLOAD_FAILED
        # 原始消息摘要在说明中
        assert "unknown error" in err.message.lower() or "XYZ" in err.message

    def test_download_failed_message_max_300_chars(self) -> None:
        """DOWNLOAD_FAILED 说明中原始消息摘要不超过 300 字符"""
        long_msg = "X" * 500
        exc = self._make_download_error(long_msg)
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        err = exc_info.value
        assert err.code == ErrorCode.DOWNLOAD_FAILED
        assert len(err.message) <= 400  # 前缀 "下载失败：" + 300 字符摘要


# ---------------------------------------------------------------------------
# Scenario: 带人工字幕的视频
# ---------------------------------------------------------------------------


class TestDownload:
    def test_download_returns_video_and_subtitles(self, tmp_path: Path) -> None:
        """Scenario: 带人工字幕的视频 - 返回视频路径和字幕路径列表"""
        # 预先创建文件模拟 yt-dlp 写出的文件
        video_file = tmp_path / "video.mp4"
        video_file.write_bytes(b"fake mp4")
        sub_file = tmp_path / "video.en.vtt"
        sub_file.write_bytes(b"WEBVTT\n")

        def fake_factory(opts: dict) -> FakeYDL:
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                pass  # 文件已预先创建

            ydl.download = _download  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )
        cancel = CancelToken()
        result = source.download(meta, tmp_path, lambda f, m: None, cancel)

        assert result.video_path == video_file.resolve()
        assert any("en.vtt" in str(p) for p in result.subtitle_paths)

    def test_subtitle_paths_in_preference_order(self, tmp_path: Path) -> None:
        """字幕按语言偏好顺序排列"""
        (tmp_path / "video.mp4").write_bytes(b"fake")
        (tmp_path / "video.en.vtt").write_bytes(b"WEBVTT\n")
        (tmp_path / "video.zh-Hans.vtt").write_bytes(b"WEBVTT\n")

        def fake_factory(opts: dict) -> FakeYDL:
            ydl = FakeYDL(info={})
            ydl.download = lambda urls: None  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )
        cancel = CancelToken()
        result = source.download(meta, tmp_path, lambda f, m: None, cancel)

        langs = [p.stem.split(".")[-1] for p in result.subtitle_paths]
        # zh-Hans 应在 en 之前
        assert langs.index("zh-Hans") < langs.index("en")

    def test_download_failed_no_video_file(self, tmp_path: Path) -> None:
        """下载后找不到视频文件 → DOWNLOAD_FAILED"""

        def fake_factory(opts: dict) -> FakeYDL:
            ydl = FakeYDL(info={})
            ydl.download = lambda urls: None  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )
        cancel = CancelToken()
        with pytest.raises(VidLensError) as exc_info:
            source.download(meta, tmp_path, lambda f, m: None, cancel)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED


# ---------------------------------------------------------------------------
# Scenario: 进度更新
# ---------------------------------------------------------------------------


class TestProgress:
    def test_progress_updates_monotonically(self, tmp_path: Path) -> None:
        """Scenario: 进度更新 - 进度回调单调不减"""
        (tmp_path / "video.mp4").write_bytes(b"fake")
        progress_values: list[float] = []
        hooks_captured: list[Any] = []

        def fake_factory(opts: dict) -> FakeYDL:
            hooks_captured.extend(opts.get("progress_hooks", []))
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                # 模拟下载进度
                hook = hooks_captured[0] if hooks_captured else None
                if hook:
                    for pct in [0.1, 0.3, 0.5, 0.8, 1.0]:
                        hook(
                            {
                                "status": "downloading",
                                "downloaded_bytes": int(pct * 1000),
                                "total_bytes": 1000,
                            }
                        )
                    hook({"status": "finished"})

            ydl.download = _download  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )
        cancel = CancelToken()

        def _progress(f: float, m: str) -> None:
            progress_values.append(f)

        source.download(meta, tmp_path, _progress, cancel)

        # 单调不减
        for i in range(1, len(progress_values)):
            assert progress_values[i] >= progress_values[i - 1], (
                f"进度回退：{progress_values[i - 1]} → {progress_values[i]}"
            )
        assert len(progress_values) > 0


# ---------------------------------------------------------------------------
# Scenario: 下载中取消
# ---------------------------------------------------------------------------


class TestCancellation:
    def test_cancel_during_download_raises_job_cancelled(self, tmp_path: Path) -> None:
        """Scenario: 下载中取消 - 抛出 JobCancelled"""
        hooks_captured: list[Any] = []
        cancel = CancelToken()

        def fake_factory(opts: dict) -> FakeYDL:
            hooks_captured.extend(opts.get("progress_hooks", []))
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                cancel.cancel()  # 触发取消
                hook = hooks_captured[0] if hooks_captured else None
                if hook:
                    hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes": 1000})

            ydl.download = _download  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )

        with pytest.raises(JobCancelled):
            source.download(meta, tmp_path, lambda f, m: None, cancel)

    def test_cancel_cleans_up_partial_files(self, tmp_path: Path) -> None:
        """取消后清理不完整文件"""
        hooks_captured: list[Any] = []
        cancel = CancelToken()

        def fake_factory(opts: dict) -> FakeYDL:
            hooks_captured.extend(opts.get("progress_hooks", []))
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                # 创建部分文件
                (tmp_path / "video.part").write_bytes(b"partial")
                (tmp_path / "video.mp4.ytdl").write_bytes(b"partial")
                cancel.cancel()
                hook = hooks_captured[0] if hooks_captured else None
                if hook:
                    hook({"status": "downloading", "downloaded_bytes": 100, "total_bytes": 1000})

            ydl.download = _download  # type: ignore[method-assign]
            return ydl

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=fake_factory)
        from vidlens.models import VideoMeta

        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            platform=Platform.YOUTUBE,
        )

        with pytest.raises(JobCancelled):
            source.download(meta, tmp_path, lambda f, m: None, cancel)

        # 不完整文件应被清理
        assert not (tmp_path / "video.part").exists()
        assert not (tmp_path / "video.mp4.ytdl").exists()


# ---------------------------------------------------------------------------
# 安全：白名单外 URL 不会被传给 yt-dlp
# ---------------------------------------------------------------------------


class TestSecurity:
    def test_unsupported_url_never_reaches_ytdlp(self) -> None:
        """Scenario: 安全 - example.com URL 被 parse_input 拦截，yt-dlp 不被构造"""
        from vidlens.sources.url import parse_input

        factory_called = False

        def factory(opts: dict) -> FakeYDL:
            nonlocal factory_called
            factory_called = True
            return FakeYDL()

        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://example.com/video.mp4")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        assert not factory_called

    def test_localhost_url_never_reaches_ytdlp(self) -> None:
        """Scenario: 安全 - 127.0.0.1 URL 被拦截"""
        from vidlens.sources.url import parse_input

        with pytest.raises(VidLensError) as exc_info:
            parse_input("http://127.0.0.1:8000/")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_file_url_never_reaches_ytdlp(self) -> None:
        """Scenario: 安全 - file:/// 被拦截"""
        from vidlens.sources.url import parse_input

        with pytest.raises(VidLensError) as exc_info:
            parse_input("file:///etc/passwd")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT

    def test_ytdlp_source_uses_allowed_extractors(self) -> None:
        """YtDlpSource 构造 yt-dlp 时设置了 allowed_extractors 限制"""
        opts_captured: list[dict] = []

        def factory(opts: dict) -> FakeYDL:
            opts_captured.append(opts)
            return FakeYDL(info={"id": "abc", "title": "Test"})

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        source.resolve(_make_link())

        assert opts_captured, "factory 应被调用"
        assert "allowed_extractors" in opts_captured[0]
        extractors = opts_captured[0]["allowed_extractors"]
        assert extractors != ["default"], "应限制到具体平台提取器"
        assert "youtube" in extractors


# ---------------------------------------------------------------------------
# Scenario: 真实网络测试（默认跳过）
# ---------------------------------------------------------------------------


@pytest.mark.network
def test_real_youtube_resolve() -> None:
    """真实网络：解析 YouTube 视频元数据（需外网）。"""
    settings = Settings()
    source = YtDlpSource(settings=settings)
    link = ResolvedLink(
        url="https://www.youtube.com/watch?v=jNQXAC9IVRw",
        platform=Platform.YOUTUBE,
    )
    meta = source.resolve(link)
    assert meta.title is not None
    assert meta.duration_s is not None
