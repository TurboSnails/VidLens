"""yt-dlp 适配层：元数据解析与视频下载。"""

from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

# 导入即注册平台处理器；不能依赖调用方先导入 url.py
import vidlens.sources.bilibili
import vidlens.sources.douyin
import vidlens.sources.x
import vidlens.sources.youtube  # noqa: F401
from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
    format_timestamp,
)
from vidlens.sources.base import get_handler

logger = logging.getLogger(__name__)

# yt-dlp 类型忽略（ignore_missing_imports 已在 mypy 配置）
try:
    import yt_dlp
    import yt_dlp.utils as _ytutils

    _YoutubeDL = yt_dlp.YoutubeDL
    _DownloadError = _ytutils.DownloadError
    _ExtractorError = _ytutils.ExtractorError
except ImportError:  # pragma: no cover
    raise

# 字幕语言偏好顺序（和下载选项一致）
_SUBTITLE_LANGS = ["zh-Hans", "zh-Hant", "zh", "zh-CN", "en", "en-US", "en-GB"]

# 视频文件扩展名（glob 兜底时只接受这些）
_VIDEO_EXTS = frozenset({".mp4", ".mkv", ".webm", ".mov"})

# 分片文件模式（如 video.f140.mp4）
_FRAG_RE = re.compile(r"\.[fF]\d+\.")

# 错误关键词映射表：(关键词列表, ErrorCode, 说明模板)
# 注意：人机校验条目必须在通用 sign in 之前，否则会被误判
_ERROR_MAP: list[tuple[list[str], ErrorCode, str]] = [
    # Issue 2: YouTube 人机校验（比通用 sign in 更具体，排在前面）
    (
        ["not a bot", "confirm you're not a bot", "confirm that you're not a bot"],
        ErrorCode.LOGIN_REQUIRED,
        "YouTube 触发了人机验证（反爬限制），请稍后重试；"
        "若持续出现，可设置环境变量 VIDLENS_COOKIES_FROM_BROWSER=chrome 使用浏览器登录状态。",
    ),
    # 通用登录（registered users：B 站等「仅登录用户可看」）
    (
        ["sign in", "login", "log in", "signin", "registered users"],
        ErrorCode.LOGIN_REQUIRED,
        "该视频需要登录才能访问，可设置环境变量 VIDLENS_COOKIES_FROM_BROWSER=chrome 后重试。",
    ),
    (["private"], ErrorCode.PRIVATE_VIDEO, "该视频为私密视频，无法访问。"),
    # B 站：「may be deleted or geo-restricted」两种可能分不清，排在通用 geo 之前
    (
        ["deleted or geo-restricted"],
        ErrorCode.VIDEO_UNAVAILABLE,
        "该视频可能已被删除，或在当前地区不可观看。",
    ),
    # 限流（B 站返回 412 或风控页）
    (
        ["rate limit", "http error 412", "precondition failed"],
        ErrorCode.DOWNLOAD_FAILED,
        "平台提示请求太频繁（被限流），请过几分钟再重试。",
    ),
    (
        ["not available in your country", "geo", "georestrict", "region"],
        ErrorCode.GEO_RESTRICTED,
        "该视频在当前地区受到限制，无法访问。",
    ),
    (
        ["video unavailable", "has been removed", "404", "does not exist", "unavailable"],
        ErrorCode.VIDEO_UNAVAILABLE,
        "该视频链接已失效或视频已被删除。",
    ),
    (["no video"], ErrorCode.NO_VIDEO, "该链接中未找到视频内容。"),
]


def _map_ydl_error(exc: Exception) -> VidLensError:
    """把 yt-dlp 异常映射为 VidLensError。

    优先从 VidLensExtractorError 解包原始 VidLensError（携带抖音等平台给出的原因文本）；
    其余错误按关键词映射表处理，兜底 DOWNLOAD_FAILED。
    """
    # 先尝试从 VidLensExtractorError 解包原始 VidLensError。
    # 检查范围：exc 本身、exc_info[1]、__cause__、__context__（yt-dlp 版本不同，包装方式有差异）
    _candidates: list[BaseException] = [exc]
    if isinstance(exc, _DownloadError):
        exc_info = getattr(exc, "exc_info", None)
        if exc_info is not None and len(exc_info) >= 2 and exc_info[1] is not None:
            _candidates.append(exc_info[1])
    if exc.__cause__ is not None:
        _candidates.append(exc.__cause__)
    if exc.__context__ is not None:
        _candidates.append(exc.__context__)
    for _candidate in _candidates:
        vidlens_err = getattr(_candidate, "vidlens_error", None)
        if isinstance(vidlens_err, VidLensError):
            return vidlens_err

    msg = str(exc).lower()
    for keywords, code, description in _ERROR_MAP:
        if any(kw in msg for kw in keywords):
            return VidLensError(code, description)
    # 其他：DOWNLOAD_FAILED，附原始消息摘要
    raw = str(exc)
    summary = raw[:300] if len(raw) > 300 else raw
    return VidLensError(ErrorCode.DOWNLOAD_FAILED, f"下载失败：{summary}")


def _is_subtitle_error(exc: Exception) -> bool:
    """判断异常是否由字幕下载失败引起。"""
    return "subtitle" in str(exc).lower()


class _DiscardLogger:
    """丢弃 yt-dlp 的全部输出。

    它默认把错误（含视频链接）直接写到标准错误，绕过本项目的日志脱敏；
    失败原因仍通过异常抛出。
    """

    def debug(self, message: str) -> None:
        pass

    def info(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        pass

    def error(self, message: str) -> None:
        pass


def _default_ydl_factory(opts: dict[str, Any]) -> Any:
    return _YoutubeDL(opts)


class YtDlpSource:
    """yt-dlp 适配的 VideoSource 实现。

    ydl_factory 用于测试注入假实现；默认构造 yt_dlp.YoutubeDL(opts)。
    """

    def __init__(
        self,
        settings: Settings,
        ydl_factory: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._ydl_factory = ydl_factory or _default_ydl_factory

    # ------------------------------------------------------------------
    # VideoSource.resolve
    # ------------------------------------------------------------------

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        """通过 yt-dlp 提取元数据并检查时长上限。"""
        opts = self._base_opts(link.platform, download=False)
        try:
            with self._ydl_factory(opts) as ydl:
                self._register_extra_extractors(ydl, link.platform)
                info = ydl.extract_info(link.url, download=False)
        except (_DownloadError, _ExtractorError) as exc:
            raise _map_ydl_error(exc) from exc
        except Exception as exc:
            raise _map_ydl_error(exc) from exc

        if info is None:
            raise VidLensError(ErrorCode.VIDEO_UNAVAILABLE, "无法获取视频信息。")

        duration = info.get("duration")
        if duration is not None:
            try:
                duration = float(duration)
            except (TypeError, ValueError):
                duration = None

        # 时长检查
        if duration is not None and duration > self._settings.max_duration_s:
            actual = format_timestamp(duration)
            limit = format_timestamp(self._settings.max_duration_s)
            raise VidLensError(
                ErrorCode.VIDEO_TOO_LONG,
                f"视频时长（{actual}）超过上限（{limit}），无法处理。",
            )

        # 上传日期格式化：YYYYMMDD → YYYY-MM-DD
        upload_date_raw: str | None = info.get("upload_date")
        upload_date: str | None = None
        if upload_date_raw and re.match(r"^\d{8}$", upload_date_raw):
            upload_date = f"{upload_date_raw[:4]}-{upload_date_raw[4:6]}-{upload_date_raw[6:]}"

        uploader = info.get("uploader") or info.get("channel") or info.get("uploader_id")

        # 抖音、B 站：VideoMeta.url 使用 info["webpage_url"]（规范化的作品页 URL）
        # 供后续 download() 使用，避免使用短链
        video_url = link.url
        if link.platform in (Platform.DOUYIN, Platform.BILIBILI) and info.get("webpage_url"):
            video_url = str(info["webpage_url"])

        return VideoMeta(
            url=video_url,
            platform=link.platform,
            video_id=info.get("id") or None,
            title=info.get("title") or None,
            uploader=uploader or None,
            duration_s=duration,
            thumbnail_url=info.get("thumbnail") or None,
            upload_date=upload_date,
        )

    # ------------------------------------------------------------------
    # VideoSource.download
    # ------------------------------------------------------------------

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        """下载视频与字幕到 dest_dir。"""
        dest_dir.mkdir(parents=True, exist_ok=True)
        opts = self._base_opts(meta.platform, download=True)
        opts.update(
            {
                "format": "bv*[height<=720]+ba/b[height<=720]/b",
                "merge_output_format": "mp4",
                "outtmpl": str(dest_dir / "video.%(ext)s"),
                "writesubtitles": True,
                "writeautomaticsub": False,
                "subtitleslangs": list(_SUBTITLE_LANGS),
                "subtitlesformat": "vtt",
                "noplaylist": True,
            }
        )
        try:
            info = self._run_download(meta.url, dest_dir, opts, progress, cancel, meta.platform)
        except _SubtitleDownloadError as sub_err:
            # Issue 4: 字幕下载失败 → 降级重试，不下载字幕
            logger.warning("字幕下载失败（%s），降级为无字幕重试", sub_err.original)
            _cleanup_partial(dest_dir)
            opts_no_sub = dict(opts)
            opts_no_sub["writesubtitles"] = False
            info = self._run_download(
                meta.url, dest_dir, opts_no_sub, progress, cancel, meta.platform
            )
            return self._collect_result(dest_dir, info, with_subtitles=False)

        return self._collect_result(dest_dir, info, with_subtitles=True)

    def _run_download(
        self,
        url: str,
        dest_dir: Path,
        opts: dict[str, Any],
        progress: ProgressCallback,
        cancel: CancelToken,
        platform: Platform | None = None,
    ) -> dict[str, Any] | None:
        """执行一次 yt-dlp 下载，返回 info dict（含 requested_downloads）。

        取消时抛 JobCancelled；字幕失败时抛 _SubtitleDownloadError；其他失败抛 VidLensError。
        """
        _cancel_flag: list[bool] = [False]
        _last_fraction: list[float] = [0.0]
        # 两个流（视频+音频）各占 50% 进度
        _stream_progress: list[float] = [0.0, 0.0]
        _stream_index: list[int] = [0]

        def _progress_hook(d: dict[str, Any]) -> None:
            if cancel.cancelled:
                _cancel_flag[0] = True
                raise _CancelSignal()

            # Issue 7: 字幕下载 hook 不计入视频进度
            filename = d.get("filename", "")
            if filename.endswith(".vtt"):
                return

            status = d.get("status")
            if status == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if total > 0:
                    frac = downloaded / total
                    idx = _stream_index[0]
                    _stream_progress[idx] = frac
                    overall = (_stream_progress[0] + _stream_progress[1]) / 2
                    if overall > _last_fraction[0]:
                        _last_fraction[0] = overall
                    progress(_last_fraction[0], "正在下载…")
            elif status == "finished":
                idx = _stream_index[0]
                _stream_progress[idx] = 1.0
                if idx == 0:
                    _stream_index[0] = 1
                    _stream_progress[1] = 0.0
                overall = (_stream_progress[0] + _stream_progress[1]) / 2
                if overall > _last_fraction[0]:
                    _last_fraction[0] = overall
                progress(_last_fraction[0], "正在下载…")

        opts = dict(opts)
        opts["progress_hooks"] = [_progress_hook]

        try:
            with self._ydl_factory(opts) as ydl:
                self._register_extra_extractors(ydl, platform)
                # Issue 5: 用 extract_info(download=True) 以获取 requested_downloads 中的 filepath
                info = ydl.extract_info(url, download=True)
        except _CancelSignal:
            _cleanup_partial(dest_dir)
            raise JobCancelled() from None
        except (_DownloadError, _ExtractorError) as exc:
            if _cancel_flag[0]:
                _cleanup_partial(dest_dir)
                raise JobCancelled() from None
            # Issue 4: 字幕失败单独处理
            if _is_subtitle_error(exc):
                raise _SubtitleDownloadError(exc) from exc
            raise _map_ydl_error(exc) from exc
        except JobCancelled:
            _cleanup_partial(dest_dir)
            raise
        except Exception as exc:
            if _cancel_flag[0]:
                _cleanup_partial(dest_dir)
                raise JobCancelled() from None
            raise _map_ydl_error(exc) from exc

        if _cancel_flag[0] or cancel.cancelled:
            _cleanup_partial(dest_dir)
            raise JobCancelled() from None

        result: dict[str, Any] | None = info  # yt-dlp returns Any
        return result

    def _collect_result(
        self,
        dest_dir: Path,
        info: dict[str, Any] | None,
        *,
        with_subtitles: bool,
    ) -> DownloadedMedia:
        """从 dest_dir 收集下载结果，返回 DownloadedMedia。"""
        # Issue 5: 优先从 requested_downloads[0]['filepath'] 获取视频路径
        video_path: Path | None = None
        if info:
            downloads = info.get("requested_downloads") or []
            if downloads:
                fp = downloads[0].get("filepath")
                if fp:
                    candidate = Path(fp)
                    if candidate.exists() and candidate.suffix in _VIDEO_EXTS:
                        video_path = candidate

        if video_path is None:
            # 兜底：glob 只接受视频扩展名，排除 .vtt 和分片
            candidates = [
                p
                for p in dest_dir.glob("video.*")
                if p.suffix in _VIDEO_EXTS and not _FRAG_RE.search(p.name)
            ]
            if not candidates:
                raise VidLensError(ErrorCode.DOWNLOAD_FAILED, "下载完成但未找到视频文件。")
            video_path = sorted(candidates)[0]

        # 收集字幕
        subtitle_paths: list[Path] = []
        if with_subtitles:
            seen: set[Path] = set()
            for lang in _SUBTITLE_LANGS:
                p = dest_dir / f"video.{lang}.vtt"
                if p.exists() and p not in seen:
                    subtitle_paths.append(p)
                    seen.add(p)
            for p in sorted(dest_dir.glob("video.*.vtt")):
                if p not in seen:
                    subtitle_paths.append(p)
                    seen.add(p)

        return DownloadedMedia(
            video_path=video_path.resolve(),
            subtitle_paths=[p.resolve() for p in subtitle_paths],
        )

    # ------------------------------------------------------------------
    # 内部辅助
    # ------------------------------------------------------------------

    def _register_extra_extractors(self, ydl: Any, platform: Platform | None) -> None:
        """为平台注册额外的 yt-dlp 提取器实例（如抖音自定义 IE）。

        在 YoutubeDL 构造后、extract_info 调用前执行。
        """
        if platform is None:
            return
        handler = get_handler(platform)
        if handler is not None:
            for ie_cls in handler.extra_extractors:
                ydl.add_info_extractor(ie_cls())

    def _base_opts(self, platform: Platform, *, download: bool) -> dict[str, Any]:
        """构造基础 yt-dlp 选项。

        Issue 3: 找不到平台处理器时抛 UNSUPPORTED_URL，绝不退回 ['default']。
        """
        handler = get_handler(platform)
        if handler is None:
            raise VidLensError(
                ErrorCode.UNSUPPORTED_URL,
                f"平台 {platform} 未注册处理器，无法下载，请通过受支持链接提交任务。",
            )
        extractor_names = handler.extractor_names

        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "logger": _DiscardLogger(),
            "allowed_extractors": extractor_names,
            "js_runtimes": {"node": {}, "deno": {}},
        }

        if not download:
            opts["skip_download"] = True

        if platform == Platform.BILIBILI:
            # 多 P 视频只取一个分 P（链接带 p 时取第 p P，否则第 1 P），解析阶段也不展开合集
            opts["noplaylist"] = True
            # 720p 以内优先 H.264：AV1 软解慢，部分 ffmpeg 构建不带 AV1 解码器
            opts["format_sort"] = ["vcodec:h264"]

        if self._settings.cookies_from_browser:
            opts["cookiesfrombrowser"] = (self._settings.cookies_from_browser,)

        return opts


class _CancelSignal(Exception):
    """进度 hook 中抛出以通知取消。"""


class _SubtitleDownloadError(Exception):
    """字幕下载失败时在 _run_download 内部抛出，触发无字幕重试。"""

    def __init__(self, original: Exception) -> None:
        super().__init__(str(original))
        self.original = original


def _cleanup_partial(dest_dir: Path) -> None:
    """删除 dest_dir 下的不完整下载文件。"""
    patterns = ["*.part", "*.ytdl", "video.*", "*.vtt"]
    for pattern in patterns:
        for p in dest_dir.glob(pattern):
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)
