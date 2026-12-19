"""本地上传视频 / 音频文件的源适配层。

LocalFileSource 是兜底实现：正常情况下流水线不会调用它
（upload 任务的 meta.json / media.json 由 JobManager.submit_upload 预写）。
若上传文件已被删除，download 抛中文错误提示用户重新上传。
"""

from __future__ import annotations

import json
import logging
import subprocess
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
)

logger = logging.getLogger(__name__)

# 允许上传的文件扩展名（不含点，小写）；类型最终以 ffprobe 读出的内容为准
VIDEO_EXTENSIONS: frozenset[str] = frozenset({"mp4", "mov", "m4v", "mkv", "webm", "avi"})
AUDIO_EXTENSIONS: frozenset[str] = frozenset({"mp3", "m4a", "wav", "aac", "flac", "ogg", "opus"})
UPLOAD_EXTENSIONS: frozenset[str] = VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


class MediaProbe(NamedTuple):
    """ffprobe 探测结果。has_video 不计专辑封面（attached_pic）。"""

    has_video: bool
    has_audio: bool
    duration_s: float | None


_EMPTY_PROBE = MediaProbe(has_video=False, has_audio=False, duration_s=None)

# 探测函数注入类型（测试用）
FfprobeFn = Callable[[Path], MediaProbe]


def probe_media(path: Path) -> MediaProbe:
    """用 ffprobe 探测文件是否含真实视频流、音频流，并读出时长。

    专辑封面（disposition.attached_pic=1 的视频流）不算视频。
    任何错误（ffprobe 不可用、超时、输出无法解析）都返回全假。
    """
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                "-show_format",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return _EMPTY_PROBE
    if result.returncode != 0:
        return _EMPTY_PROBE
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            return _EMPTY_PROBE
        streams = [s for s in data.get("streams") or [] if isinstance(s, dict)]
        has_video = any(
            s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")
            for s in streams
        )
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        raw_duration = (data.get("format") or {}).get("duration")
        duration: float | None = None
        if raw_duration is not None:
            try:
                duration = float(raw_duration)
            except (ValueError, TypeError):
                duration = None
        return MediaProbe(has_video=has_video, has_audio=has_audio, duration_s=duration)
    except (json.JSONDecodeError, ValueError, TypeError, AttributeError):
        return _EMPTY_PROBE


def sanitize_display_name(filename: str) -> str:
    """把用户提供的文件名转为安全的显示名。

    规则（D5）：
    1. 取路径最后一段（去掉路径分隔符）。
    2. 去掉控制字符（Unicode 分类 Cc 以及 chr < 32）。
    3. 截断到 120 字符，保留扩展名。
    4. 空结果时回退为「未命名视频」。
    """
    # 1. 取最后一段（同时处理 / 和 \）
    name = filename
    # 逐步剥除路径成分，处理 / 和 \
    for sep in ("/", "\\"):
        parts = name.split(sep)
        # 取最后一个非空段
        for part in reversed(parts):
            stripped = part.strip()
            if stripped:
                name = stripped
                break
        else:
            name = parts[-1] if parts else name

    # 2. 去控制字符
    name = "".join(c for c in name if ord(c) >= 32 and unicodedata.category(c) != "Cc").strip()

    if not name:
        return "未命名视频"

    # 3. 截断到 120 字符，保留扩展名
    max_len = 120
    if len(name) <= max_len:
        return name

    p = Path(name)
    ext = p.suffix  # e.g. ".mp4"
    stem = p.stem

    keep_stem = max_len - len(ext)
    if keep_stem <= 0:
        # 扩展名本身超长（罕见），直接截断
        return name[:max_len]
    return stem[:keep_stem] + ext


class LocalFileSource:
    """VideoSource 实现，用于本地上传视频文件。

    正常流程：流水线因 meta.json / media.json 已预写而跳过 resolve / download 两阶段。
    异常流程（上传文件已被删）：download 抛出中文错误，提示用户重新上传。

    ffprobe_fn 用于测试注入假 ffprobe；生产环境使用 probe_media。
    """

    def __init__(
        self,
        settings: Settings,
        ffprobe_fn: FfprobeFn | None = None,
    ) -> None:
        self._settings = settings
        self._ffprobe_fn = ffprobe_fn or probe_media

    # ------------------------------------------------------------------
    # VideoSource 协议
    # ------------------------------------------------------------------

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        """从 link.url（格式 "local:<显示名>"）重建 VideoMeta。

        正常路径下流水线不会调用本方法（meta.json 已预写）。
        若被调用，仅返回从 url 派生的基本元数据，不访问磁盘。
        """
        display_name = link.url.removeprefix("local:")
        title = Path(display_name).stem or display_name
        return VideoMeta(
            url=link.url,
            platform=Platform.LOCAL,
            title=title,
            uploader=None,
            duration_s=None,
        )

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        """返回已上传的视频文件。若文件已不存在，抛出中文错误。

        Pipeline 只在 media.json 中的 video_path 不存在时才调用本方法。
        先尝试从 upload/ 子目录找到文件；若仍找不到，提示用户重新上传。
        """
        cancel.raise_if_cancelled()

        upload_dir = dest_dir / "upload"
        if upload_dir.exists():
            for f in sorted(upload_dir.iterdir()):
                if f.is_file() and f.suffix.lower().lstrip(".") in UPLOAD_EXTENSIONS:
                    progress(1.0, "使用已上传的文件")
                    return DownloadedMedia(video_path=f.resolve())

        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "上传的文件已不存在，请重新上传",
        )
