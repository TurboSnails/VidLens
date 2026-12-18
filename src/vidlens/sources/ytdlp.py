"""yt-dlp 适配层：元数据解析与视频下载。"""

from __future__ import annotations

import contextlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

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

# 错误关键词映射表：(关键词列表, ErrorCode, 说明模板)
_ERROR_MAP: list[tuple[list[str], ErrorCode, str]] = [
    (
        ["sign in", "login", "log in", "signin"],
        ErrorCode.LOGIN_REQUIRED,
        "该视频需要登录才能访问，可设置环境变量 VIDLENS_COOKIES_FROM_BROWSER=chrome 后重试。",
    ),
    (["private"], ErrorCode.PRIVATE_VIDEO, "该视频为私密视频，无法访问。"),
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
    """把 yt-dlp 异常映射为 VidLensError。"""
    # 解包 DownloadError 中可能包含的原始异常
    msg = str(exc).lower()
    for keywords, code, description in _ERROR_MAP:
        if any(kw in msg for kw in keywords):
            return VidLensError(code, description)
    # 其他：DOWNLOAD_FAILED，附原始消息摘要
    raw = str(exc)
    summary = raw[:300] if len(raw) > 300 else raw
    return VidLensError(ErrorCode.DOWNLOAD_FAILED, f"下载失败：{summary}")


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

        return VideoMeta(
            url=link.url,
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

        # 进度追踪：视频和音频流分开下载时保证单调不减
        # yt-dlp 对合并格式会触发多次 hook，用 _frag_state 追踪
        _cancel_flag: list[bool] = [False]
        _last_fraction: list[float] = [0.0]
        # 两个流（视频+音频）的进度
        _stream_progress: list[float] = [0.0, 0.0]
        _stream_index: list[int] = [0]

        def _progress_hook(d: dict[str, Any]) -> None:
            if cancel.cancelled:
                _cancel_flag[0] = True
                raise _CancelSignal()

            status = d.get("status")
            if status == "downloading":
                downloaded = d.get("downloaded_bytes") or 0
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                if total > 0:
                    frac = downloaded / total
                    # 更新当前流进度
                    idx = _stream_index[0]
                    _stream_progress[idx] = frac
                    # 整体进度：两个流各占 50%
                    overall = (_stream_progress[0] + _stream_progress[1]) / 2
                    # 保证单调不减
                    if overall > _last_fraction[0]:
                        _last_fraction[0] = overall
                    progress(_last_fraction[0], "正在下载…")
            elif status == "finished":
                # 当前流完成，切到下一个流
                idx = _stream_index[0]
                _stream_progress[idx] = 1.0
                if idx == 0:
                    _stream_index[0] = 1
                    _stream_progress[1] = 0.0
                overall = (_stream_progress[0] + _stream_progress[1]) / 2
                if overall > _last_fraction[0]:
                    _last_fraction[0] = overall
                progress(_last_fraction[0], "正在下载…")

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
                "progress_hooks": [_progress_hook],
            }
        )

        try:
            with self._ydl_factory(opts) as ydl:
                ydl.download([meta.url])
        except _CancelSignal:
            _cleanup_partial(dest_dir)
            raise JobCancelled() from None
        except (_DownloadError, _ExtractorError) as exc:
            # 检查是否是取消信号被包装
            if _cancel_flag[0]:
                _cleanup_partial(dest_dir)
                raise JobCancelled() from None
            raise _map_ydl_error(exc) from exc
        except JobCancelled:
            _cleanup_partial(dest_dir)
            raise
        except Exception as exc:
            if _cancel_flag[0]:
                _cleanup_partial(dest_dir)
                raise JobCancelled() from None
            raise _map_ydl_error(exc) from exc

        # 再次检查取消（hook 可能未被调用的情况）
        if _cancel_flag[0] or cancel.cancelled:
            _cleanup_partial(dest_dir)
            raise JobCancelled() from None

        # 找到视频文件
        video_path = dest_dir / "video.mp4"
        if not video_path.exists():
            # 尝试其他扩展名
            candidates = list(dest_dir.glob("video.*"))
            candidates = [p for p in candidates if p.suffix not in (".part", ".ytdl")]
            if not candidates:
                raise VidLensError(ErrorCode.DOWNLOAD_FAILED, "下载完成但未找到视频文件。")
            video_path = candidates[0]

        # 按语言偏好顺序收集字幕文件
        subtitle_paths: list[Path] = []
        seen: set[Path] = set()
        for lang in _SUBTITLE_LANGS:
            # yt-dlp 写出的字幕格式：video.<lang>.vtt
            p = dest_dir / f"video.{lang}.vtt"
            if p.exists() and p not in seen:
                subtitle_paths.append(p)
                seen.add(p)
        # 再加入其他可能的 vtt 文件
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

    def _base_opts(self, platform: Platform, *, download: bool) -> dict[str, Any]:
        """构造基础 yt-dlp 选项。"""
        handler = get_handler(platform)
        extractor_names = handler.extractor_names if handler else ["default"]

        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "allowed_extractors": extractor_names,
            "js_runtimes": {"node": {}, "deno": {}},
        }

        if not download:
            opts["skip_download"] = True

        # cookies
        if self._settings.cookies_from_browser:
            opts["cookiesfrombrowser"] = (self._settings.cookies_from_browser,)

        return opts


class _CancelSignal(Exception):
    """进度 hook 中抛出以通知取消。"""


def _cleanup_partial(dest_dir: Path) -> None:
    """删除 dest_dir 下的不完整下载文件。"""
    patterns = ["*.part", "*.ytdl", "video.*", "*.vtt"]
    for pattern in patterns:
        for p in dest_dir.glob(pattern):
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)
