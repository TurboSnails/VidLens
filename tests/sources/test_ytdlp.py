"""测试 YtDlpSource：元数据解析、下载、错误映射、取消、进度。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import CancelToken, Platform, ResolvedLink, VideoMeta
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
    """模拟 YoutubeDL 的上下文管理器。

    extract_info(url, download=True) 会调用 self.download([url])，
    这样测试只需 override download 即可同时覆盖下载行为。
    """

    def __init__(self, info: dict[str, Any] | None = None, raise_exc: Exception | None = None):
        self._info = info
        self._raise_exc = raise_exc
        self.params: dict[str, Any] = {}
        self.download_called_with: list[str] = []
        self.registered_extractors: list[Any] = []

    def add_info_extractor(self, ie: Any) -> None:
        """记录通过 add_info_extractor 注册的提取器实例。"""
        self.registered_extractors.append(ie)

    def extract_info(self, url: str, download: bool = True) -> dict[str, Any] | None:
        if download:
            # 触发 download 副作用（创建文件、触发 hook 等）
            self.download([url])
        elif self._raise_exc:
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

    def test_no_handler_raises_unsupported_url(self) -> None:
        """Issue 3: _base_opts 找不到平台处理器时抛 UNSUPPORTED_URL，不退回 ['default']"""
        # 通过伪造 Platform 枚举值来触发无处理器情况
        from vidlens.errors import ErrorCode, VidLensError
        from vidlens.models import Platform, ResolvedLink

        opts_captured: list[dict] = []

        def factory(opts: dict) -> FakeYDL:
            opts_captured.append(opts)
            return FakeYDL(info={"id": "abc"})

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)

        # Platform.XIAOHONGSHU 没有注册处理器（只在 _UNSUPPORTED_BASE_DOMAINS）
        link = ResolvedLink(
            url="https://www.xiaohongshu.com/explore/abc", platform=Platform.XIAOHONGSHU
        )
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(link)
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        # factory 不应被调用
        assert not opts_captured, "找不到处理器时不应构造 yt-dlp"


# ---------------------------------------------------------------------------
# Issue 2: YouTube 人机校验消息
# ---------------------------------------------------------------------------


class TestBotDetection:
    def _make_download_error(self, msg: str) -> Exception:
        import yt_dlp.utils as u

        return u.DownloadError(msg)

    def test_bot_detection_message_specific(self) -> None:
        """Issue 2: 'confirm you're not a bot' → LOGIN_REQUIRED，特定中文说明"""
        exc = self._make_download_error(
            "Sign in to confirm you're not a bot. This helps protect our community."
        )
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        err = exc_info.value
        assert err.code == ErrorCode.LOGIN_REQUIRED
        # 说明应提及人机验证，而非通用登录
        assert "人机验证" in err.message
        assert "VIDLENS_COOKIES_FROM_BROWSER" in err.message

    def test_bot_detection_ranked_before_generic_signin(self) -> None:
        """Issue 2: 机器人验证消息优先于通用 sign in 匹配"""
        exc = self._make_download_error("Sign in to confirm you're not a bot")
        source, _ = _make_source(raise_exc=exc)
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link())
        # 人机验证说明比通用登录说明更具体
        assert "人机验证" in exc_info.value.message


# ---------------------------------------------------------------------------
# Issue 4: 字幕下载失败降级重试
# ---------------------------------------------------------------------------


class TestSubtitleFallback:
    def test_subtitle_error_retries_without_subtitles(self, tmp_path: Path) -> None:
        """Issue 4: 字幕下载失败时降级为无字幕重试，返回空字幕列表"""
        import yt_dlp.utils as u

        call_count = [0]
        opts_list: list[dict] = []

        def fake_factory(opts: dict) -> FakeYDL:
            opts_list.append(opts)
            call_count[0] += 1
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                # 第一次调用时模拟字幕下载失败
                if call_count[0] == 1:
                    raise u.DownloadError("ERROR: unable to download subtitle: HTTP Error 429")
                # 第二次（无字幕重试）：写出视频文件
                (tmp_path / "video.mp4").write_bytes(b"fake")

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

        # 重试了 2 次
        assert call_count[0] == 2
        # 第二次选项中 writesubtitles=False
        assert opts_list[1].get("writesubtitles") is False
        # 返回结果无字幕
        assert result.subtitle_paths == []

    def test_non_subtitle_error_not_retried(self, tmp_path: Path) -> None:
        """Issue 4: 非字幕错误不触发重试"""
        import yt_dlp.utils as u

        call_count = [0]

        def fake_factory(opts: dict) -> FakeYDL:
            call_count[0] += 1
            ydl = FakeYDL(info={})
            ydl.download = lambda urls: (_ for _ in ()).throw(  # type: ignore[method-assign]
                u.DownloadError("Video unavailable")
            )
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
        assert exc_info.value.code == ErrorCode.VIDEO_UNAVAILABLE
        assert call_count[0] == 1  # 只调用一次，不重试


# ---------------------------------------------------------------------------
# Issue 5: 从 requested_downloads 获取实际文件路径
# ---------------------------------------------------------------------------


class TestFilepathFromRequestedDownloads:
    def test_filepath_from_requested_downloads(self, tmp_path: Path) -> None:
        """Issue 5: 优先从 requested_downloads[0]['filepath'] 获取实际文件路径"""
        actual_file = tmp_path / "video.mkv"
        actual_file.write_bytes(b"fake mkv")

        def fake_factory(opts: dict) -> FakeYDL:
            ydl = FakeYDL(
                info={
                    "requested_downloads": [{"filepath": str(actual_file)}],
                }
            )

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

        assert result.video_path == actual_file.resolve()

    def test_glob_fallback_excludes_vtt_and_frags(self, tmp_path: Path) -> None:
        """Issue 5: glob 兜底只选视频扩展名，排除 .vtt 和分片"""
        (tmp_path / "video.mp4").write_bytes(b"fake")
        (tmp_path / "video.en.vtt").write_bytes(b"WEBVTT\n")
        (tmp_path / "video.f140.mp4").write_bytes(b"frag")

        def fake_factory(opts: dict) -> FakeYDL:
            # requested_downloads 不含 filepath
            ydl = FakeYDL(info={"requested_downloads": [{}]})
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

        # 只选 video.mp4，不选 vtt 或分片
        assert result.video_path.name == "video.mp4"


# ---------------------------------------------------------------------------
# Issue 6: X 提取器名称
# ---------------------------------------------------------------------------


class TestXExtractorNames:
    def test_x_extractor_names_are_correct_ie_names(self) -> None:
        """Issue 6: X 处理器的 extractor_names 使用正确的 IE_NAME（小写冒号格式）"""
        import yt_dlp

        from vidlens.models import Platform
        from vidlens.sources.base import get_handler

        handler = get_handler(Platform.X)
        assert handler is not None

        # 验证实际 yt-dlp 能加载这些提取器
        ydl = yt_dlp.YoutubeDL({"allowed_extractors": handler.extractor_names})
        loaded_names = set(ydl._ies.keys())
        # 至少 Twitter（主提取器）被加载
        assert "Twitter" in loaded_names, f"Twitter 提取器未加载，已加载: {loaded_names}"

    def test_x_no_invalid_extractor_names(self) -> None:
        """Issue 6: X 处理器不含旧格式的无效提取器名（TwitterBroadcast / TwitterShortenerIE）"""
        from vidlens.models import Platform
        from vidlens.sources.base import get_handler

        handler = get_handler(Platform.X)
        assert handler is not None
        # 旧格式名（大驼峰，非 IE_NAME）不应出现
        assert "TwitterBroadcast" not in handler.extractor_names
        assert "TwitterShortenerIE" not in handler.extractor_names


# ---------------------------------------------------------------------------
# Issue 7: 字幕下载 hook 不影响视频进度
# ---------------------------------------------------------------------------


class TestProgressExcludesSubtitles:
    def test_subtitle_hook_not_counted_in_progress(self, tmp_path: Path) -> None:
        """Issue 7: 字幕下载 hook 不影响视频进度，进度不会过早到顶"""
        (tmp_path / "video.mp4").write_bytes(b"fake")
        hooks_captured: list[Any] = []
        progress_values: list[float] = []

        def fake_factory(opts: dict) -> FakeYDL:
            hooks_captured.extend(opts.get("progress_hooks", []))
            ydl = FakeYDL(info={})

            def _download(urls: list[str]) -> None:
                hook = hooks_captured[0] if hooks_captured else None
                if not hook:
                    return
                # 模拟：先触发字幕 hook（不应计入进度）
                hook(
                    {
                        "status": "downloading",
                        "filename": str(tmp_path / "video.en.vtt"),
                        "downloaded_bytes": 1000,
                        "total_bytes": 1000,
                    }
                )
                hook({"status": "finished", "filename": str(tmp_path / "video.en.vtt")})
                # 再触发视频 hook
                hook(
                    {
                        "status": "downloading",
                        "filename": str(tmp_path / "video.mp4"),
                        "downloaded_bytes": 500,
                        "total_bytes": 1000,
                    }
                )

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
        source.download(meta, tmp_path, lambda f, m: progress_values.append(f), cancel)

        # 字幕 hook 后进度不应已经到达 1.0（否则视频下载阶段会没有进度更新空间）
        # 视频下载 50% 时，进度应 < 1.0
        assert any(0 < v < 1.0 for v in progress_values), (
            f"期望有 0~1.0 之间的进度值，实际: {progress_values}"
        )


# ---------------------------------------------------------------------------
# 抖音：extra_extractors 注册 & VidLensExtractorError 解包
# ---------------------------------------------------------------------------


class TestDouyinIntegration:
    def test_douyin_registers_douyin_share_ie(self) -> None:
        """YtDlpSource.resolve 对抖音任务注册 DouyinShareIE，allowed_extractors == []"""
        from vidlens.sources.douyin_ie import DouyinShareIE

        fake_instances: list[FakeYDL] = []
        opts_captured: list[dict[str, Any]] = []

        def factory(opts: dict[str, Any]) -> FakeYDL:
            opts_captured.append(opts)
            fake = FakeYDL(
                info={
                    "id": "6961737553342991651",
                    "title": "测试视频",
                    "webpage_url": "https://www.douyin.com/video/6961737553342991651",
                }
            )
            fake_instances.append(fake)
            return fake

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        link = ResolvedLink(url="https://v.douyin.com/AbCd1234/", platform=Platform.DOUYIN)
        source.resolve(link)

        assert opts_captured, "factory 应被调用"
        assert opts_captured[0]["allowed_extractors"] == [], "抖音应使用空 allowed_extractors"
        assert fake_instances, "FakeYDL 应被创建"
        ie_types = [type(ie) for ie in fake_instances[0].registered_extractors]
        assert DouyinShareIE in ie_types, "DouyinShareIE 应被注册"

    def test_douyin_download_registers_douyin_share_ie(self, tmp_path: Path) -> None:
        """YtDlpSource.download 对抖音任务同样注册 DouyinShareIE，allowed_extractors == []"""
        from vidlens.models import VideoMeta
        from vidlens.sources.douyin_ie import DouyinShareIE

        (tmp_path / "video.mp4").write_bytes(b"fake mp4")
        fake_instances: list[FakeYDL] = []
        opts_captured: list[dict[str, Any]] = []

        def factory(opts: dict[str, Any]) -> FakeYDL:
            opts_captured.append(opts)
            fake = FakeYDL(info={})
            fake.download = lambda urls: None  # type: ignore[method-assign]
            fake_instances.append(fake)
            return fake

        source = YtDlpSource(settings=Settings(), ydl_factory=factory)
        meta = VideoMeta(
            url="https://www.douyin.com/video/6961737553342991651", platform=Platform.DOUYIN
        )
        source.download(meta, tmp_path, lambda f, m: None, CancelToken())

        assert opts_captured and opts_captured[0]["allowed_extractors"] == []
        ie_types = [type(ie) for ie in fake_instances[0].registered_extractors]
        assert DouyinShareIE in ie_types

    def test_youtube_does_not_register_extra_extractors(self) -> None:
        """YouTube 任务不注册额外提取器"""
        fake_instances: list[FakeYDL] = []

        def factory(opts: dict[str, Any]) -> FakeYDL:
            fake = FakeYDL(info={"id": "abc", "title": "Test"})
            fake_instances.append(fake)
            return fake

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        source.resolve(
            ResolvedLink(
                url="https://www.youtube.com/watch?v=dQw4w9WgXcQ",
                platform=Platform.YOUTUBE,
            )
        )
        assert fake_instances[0].registered_extractors == []

    def test_x_does_not_register_extra_extractors(self) -> None:
        """X 任务不注册额外提取器"""
        fake_instances: list[FakeYDL] = []

        def factory(opts: dict[str, Any]) -> FakeYDL:
            fake = FakeYDL(info={"id": "abc", "title": "Test"})
            fake_instances.append(fake)
            return fake

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        source.resolve(
            ResolvedLink(
                url="https://x.com/user/status/1234567890",
                platform=Platform.X,
            )
        )
        assert fake_instances[0].registered_extractors == []

    def test_douyin_resolve_uses_webpage_url(self) -> None:
        """抖音 resolve 返回的 VideoMeta.url 使用 info['webpage_url']（规范化作品页）"""
        webpage_url = "https://www.douyin.com/video/6961737553342991651"

        def factory(opts: dict[str, Any]) -> FakeYDL:
            return FakeYDL(
                info={
                    "id": "6961737553342991651",
                    "title": "测试",
                    "webpage_url": webpage_url,
                }
            )

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        link = ResolvedLink(url="https://v.douyin.com/AbCd1234/", platform=Platform.DOUYIN)
        meta = source.resolve(link)
        assert meta.url == webpage_url, "VideoMeta.url 应使用 webpage_url，而非原始短链"

    def test_vidlens_extractor_error_unwrapped_in_resolve(self) -> None:
        """VidLensExtractorError 携带的 VidLensError 被 _map_ydl_error 原样返回"""
        from vidlens.sources.douyin_ie import VidLensExtractorError

        original_error = VidLensError(
            ErrorCode.VIDEO_UNAVAILABLE, "该抖音作品无法观看：抱歉，作品不见了"
        )
        extractor_error = VidLensExtractorError(original_error)

        import yt_dlp.utils as u

        download_error = u.DownloadError("vidlens:douyin: VIDEO_UNAVAILABLE: ...")
        download_error.exc_info = (type(extractor_error), extractor_error, None)  # type: ignore[attr-defined]

        def factory(opts: dict[str, Any]) -> FakeYDL:
            return FakeYDL(raise_exc=download_error)

        settings = Settings()
        source = YtDlpSource(settings=settings, ydl_factory=factory)
        link = ResolvedLink(url="https://v.douyin.com/AbCd1234/", platform=Platform.DOUYIN)

        with pytest.raises(VidLensError) as exc_info:
            source.resolve(link)
        err = exc_info.value
        # 应该是原始 VidLensError，而非关键词映射产生的
        assert err.code == ErrorCode.VIDEO_UNAVAILABLE
        assert "抱歉，作品不见了" in err.message

    def test_map_ydl_error_unwraps_via_cause(self) -> None:
        """__cause__ 链中的 VidLensExtractorError 也能被解包"""
        from vidlens.sources.douyin_ie import VidLensExtractorError
        from vidlens.sources.ytdlp import _map_ydl_error

        original_error = VidLensError(ErrorCode.NO_VIDEO, "该抖音作品是图文，暂只支持视频作品。")
        extractor_error = VidLensExtractorError(original_error)

        import yt_dlp.utils as u

        download_error = u.DownloadError("vidlens:douyin: ...")
        download_error.__cause__ = extractor_error  # type: ignore[attr-defined]

        result = _map_ydl_error(download_error)
        assert result.code == ErrorCode.NO_VIDEO
        assert "图文" in result.message


def test_ytdlp_source_registers_platform_handlers_on_its_own() -> None:
    """单独导入 YtDlpSource（不经 url.py）时，YouTube 与 X 处理器也必须已注册。

    在子进程里验证，避免本进程中其他测试已导入 url.py 掩盖问题。
    """
    import subprocess
    import sys

    code = (
        "from vidlens.sources.ytdlp import YtDlpSource\n"
        "from vidlens.sources.base import get_handler\n"
        "from vidlens.models import Platform\n"
        "assert get_handler(Platform.YOUTUBE) is not None\n"
        "assert get_handler(Platform.X) is not None\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


# ---------------------------------------------------------------------------
# B 站（add-bilibili）：yt-dlp 选项、短链提取器注册、webpage_url、错误说明
# ---------------------------------------------------------------------------

_BILI_URL = "https://www.bilibili.com/video/BV1bK411W797?p=2"


def _capture_factory(
    info: dict[str, Any] | None = None,
) -> tuple[Any, list[dict[str, Any]], list[FakeYDL]]:
    opts_captured: list[dict[str, Any]] = []
    fakes: list[FakeYDL] = []

    def factory(opts: dict[str, Any]) -> FakeYDL:
        opts_captured.append(opts)
        fake = FakeYDL(info=info if info is not None else {"id": "x", "title": "t"})
        fake.download = lambda urls: None  # type: ignore[method-assign]
        fakes.append(fake)
        return fake

    return factory, opts_captured, fakes


class TestBilibiliIntegration:
    def test_resolve_opts_and_short_ie(self) -> None:
        """B 站解析：只加载 bilibili 提取器、单 P、优先 H.264，并注册 b23 短链提取器"""
        from vidlens.sources.bilibili_ie import BilibiliShortIE

        factory, opts, fakes = _capture_factory(
            {
                "id": "BV1bK411W797_p2",
                "title": "物语 p02 帰り道",
                "uploader": "某 UP",
                "duration": 97.941,
                "upload_date": "20200516",
                "webpage_url": _BILI_URL,
            }
        )
        source = YtDlpSource(settings=Settings(), ydl_factory=factory)
        meta = source.resolve(
            ResolvedLink(url="https://b23.tv/AbCd123", platform=Platform.BILIBILI)
        )

        assert opts[0]["allowed_extractors"] == ["bilibili"]
        assert opts[0]["noplaylist"] is True
        assert opts[0]["format_sort"] == ["vcodec:h264"]
        assert [type(ie) for ie in fakes[0].registered_extractors] == [BilibiliShortIE]
        # 短链解析后原链接用规范视频页
        assert meta.url == _BILI_URL
        assert meta.platform == Platform.BILIBILI
        assert meta.title == "物语 p02 帰り道"
        assert meta.duration_s == pytest.approx(97.941)
        assert meta.upload_date == "2020-05-16"

    def test_resolve_without_webpage_url_keeps_link(self) -> None:
        factory, _, _ = _capture_factory({"id": "x", "title": "t"})
        source = YtDlpSource(settings=Settings(), ydl_factory=factory)
        meta = source.resolve(ResolvedLink(url=_BILI_URL, platform=Platform.BILIBILI))
        assert meta.url == _BILI_URL

    def test_download_opts(self, tmp_path: Path) -> None:
        from vidlens.models import VideoMeta
        from vidlens.sources.bilibili_ie import BilibiliShortIE

        (tmp_path / "video.mp4").write_bytes(b"fake mp4")
        factory, opts, fakes = _capture_factory({})
        source = YtDlpSource(settings=Settings(), ydl_factory=factory)
        source.download(
            VideoMeta(url=_BILI_URL, platform=Platform.BILIBILI),
            tmp_path,
            lambda f, m: None,
            CancelToken(),
        )
        assert opts[0]["allowed_extractors"] == ["bilibili"]
        assert opts[0]["noplaylist"] is True
        assert opts[0]["format_sort"] == ["vcodec:h264"]
        assert opts[0]["format"] == "bv*[height<=720]+ba/b[height<=720]/b"
        assert [type(ie) for ie in fakes[0].registered_extractors] == [BilibiliShortIE]

    @pytest.mark.parametrize(
        ("url", "platform"),
        [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", Platform.YOUTUBE),
            ("https://x.com/user/status/1234567890", Platform.X),
            ("https://www.douyin.com/video/6961737553342991651", Platform.DOUYIN),
        ],
    )
    def test_other_platforms_unchanged(self, url: str, platform: Platform) -> None:
        """B 站专用选项不影响其他平台"""
        factory, opts, _ = _capture_factory()
        source = YtDlpSource(settings=Settings(), ydl_factory=factory)
        source.resolve(ResolvedLink(url=url, platform=platform))
        assert "format_sort" not in opts[0]
        assert "noplaylist" not in opts[0]


class TestBilibiliErrorMessages:
    @staticmethod
    def _resolve_error(msg: str) -> VidLensError:
        import yt_dlp.utils as u

        source, _ = _make_source(raise_exc=u.DownloadError(msg))
        with pytest.raises(VidLensError) as exc_info:
            source.resolve(_make_link(_BILI_URL, Platform.BILIBILI))
        return exc_info.value

    def test_deleted_or_geo_restricted(self) -> None:
        """Scenario: 视频已删除或地区受限 → VIDEO_UNAVAILABLE，两种可能都提到"""
        err = self._resolve_error(
            "ERROR: [BiliBili] 1GJ411x7h7: This video may be deleted or geo-restricted. "
            "You might want to try a VPN or a proxy server (with --proxy)"
        )
        assert err.code == ErrorCode.VIDEO_UNAVAILABLE
        assert "删除" in err.message
        assert "地区" in err.message

    @pytest.mark.parametrize(
        "msg",
        [
            "ERROR: [BiliBili] BV1xx: You have exceeded the rate limit. Try again later",
            "ERROR: [BiliBili] BV1xx: Unable to download webpage: HTTP Error 412: "
            "Precondition Failed (caused by <HTTPError 412: Precondition Failed>)",
        ],
    )
    def test_rate_limited(self, msg: str) -> None:
        """Scenario: B 站限流 → DOWNLOAD_FAILED，提示稍后重试"""
        err = self._resolve_error(msg)
        assert err.code == ErrorCode.DOWNLOAD_FAILED
        assert "频繁" in err.message
        assert "重试" in err.message

    def test_registered_users_only(self) -> None:
        """Scenario: 需要登录 → LOGIN_REQUIRED，提示 VIDLENS_COOKIES_FROM_BROWSER"""
        err = self._resolve_error(
            "ERROR: [BiliBili] BV1xx: This video is only available for registered users. "
            "Use --cookies-from-browser or --cookies for the authentication."
        )
        assert err.code == ErrorCode.LOGIN_REQUIRED
        assert "VIDLENS_COOKIES_FROM_BROWSER" in err.message

    def test_plain_geo_still_geo_restricted(self) -> None:
        """不含「deleted」的地区限制仍按 GEO_RESTRICTED"""
        err = self._resolve_error("ERROR: This video is not available in your country")
        assert err.code == ErrorCode.GEO_RESTRICTED


# ---------------------------------------------------------------------------
# Scenario: 敏感信息不进日志（yt-dlp 不得绕过 logging 写标准错误）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["resolve", "download"])
def test_real_ytdlp_error_prints_nothing(
    path: str, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    """真实 YoutubeDL 遇到不支持的链接：不联网、不输出链接，异常照常映射"""
    url = "http://127.0.0.1:1/SECRET-PATH"
    source = YtDlpSource(settings=Settings())

    with pytest.raises(VidLensError) as exc_info:
        if path == "resolve":
            source.resolve(_make_link(url))
        else:
            meta = VideoMeta(url=url, platform=Platform.YOUTUBE)
            source.download(meta, tmp_path, lambda f, m: None, CancelToken())

    assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED
    assert "No suitable extractor" in exc_info.value.message
    captured = capfd.readouterr()
    assert "SECRET-PATH" not in captured.out + captured.err


@pytest.mark.parametrize("download", [False, True])
def test_base_opts_discard_ytdlp_output(download: bool) -> None:
    opts = YtDlpSource(settings=Settings())._base_opts(Platform.YOUTUBE, download=download)

    for method in ("debug", "info", "warning", "error"):
        getattr(opts["logger"], method)("https://youtu.be/abc")
