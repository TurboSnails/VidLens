"""跨模块共享的领域模型与流水线回调类型。

契约文件：只由 Orchestrator 修改，其他模块只读。需要新增字段时回报 Orchestrator。
"""

import threading
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, Field

from vidlens.errors import JobCancelled


class Platform(StrEnum):
    YOUTUBE = "youtube"
    X = "x"
    DOUYIN = "douyin"
    BILIBILI = "bilibili"
    # 视频本身无法下载，改用 B 站上同作者的同款视频
    WEIXIN_CHANNELS = "weixin_channels"
    # 已知但暂未支持
    XIAOHONGSHU = "xiaohongshu"
    # 用户上传的本地视频文件（不属于链接解析白名单）
    LOCAL = "local"


SUPPORTED_PLATFORMS: frozenset[Platform] = frozenset(
    {
        Platform.YOUTUBE,
        Platform.X,
        Platform.DOUYIN,
        Platform.BILIBILI,
        Platform.WEIXIN_CHANNELS,
    }
)

PLATFORM_NAMES: dict[Platform, str] = {
    Platform.YOUTUBE: "YouTube",
    Platform.X: "X（Twitter）",
    Platform.DOUYIN: "抖音",
    Platform.WEIXIN_CHANNELS: "微信视频号",
    Platform.BILIBILI: "B 站",
    Platform.XIAOHONGSHU: "小红书",
    Platform.LOCAL: "本地文件",
}


class LlmProvider(StrEnum):
    """AI 分析使用的模型来源。"""

    CODEX = "codex"  # 本机 codex 命令行（ChatGPT 登录）
    GEMINI = "gemini"  # Google Gemini API（AI Studio key）
    CLAUDE = "claude"  # Claude API


LLM_PROVIDER_NAMES: dict[LlmProvider, str] = {
    LlmProvider.CODEX: "Codex",
    LlmProvider.GEMINI: "Gemini",
    LlmProvider.CLAUDE: "Claude",
}


class ResolvedLink(BaseModel):
    """从用户输入中识别出的受支持链接。"""

    url: str
    platform: Platform


class VideoMeta(BaseModel):
    url: str  # 规范化后的原链接
    platform: Platform
    video_id: str | None = None
    title: str | None = None
    uploader: str | None = None
    duration_s: float | None = None
    thumbnail_url: str | None = None
    upload_date: str | None = None  # YYYY-MM-DD
    # 纯音频（上传的音频文件，或只有音轨的文件）：跳过截图，分析与文档按音频处理。
    # 老 meta.json 没有该字段时为 False（按视频处理）。
    audio_only: bool = False


class DownloadedMedia(BaseModel):
    """下载阶段的产物。路径均为绝对路径。"""

    video_path: Path  # 媒体文件路径（纯音频任务为音频文件，字段名沿用）
    subtitle_paths: list[Path] = Field(default_factory=list)


class TranscriptSource(StrEnum):
    SUBTITLE = "subtitle"
    ASR = "asr"
    NONE = "none"  # 无语音


class TranscriptSegment(BaseModel):
    start: float
    end: float
    text: str


class Transcript(BaseModel):
    source: TranscriptSource
    language: str | None = None
    segments: list[TranscriptSegment] = Field(default_factory=list)


class Frame(BaseModel):
    id: str  # F01、F02…按时间排序
    t: float  # 秒
    path: str  # 相对任务目录，例如 "frames/F01.jpg"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL_STATUSES: frozenset[JobStatus] = frozenset(
    {JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED}
)


class JobStage(StrEnum):
    RESOLVING = "resolving"
    DOWNLOADING = "downloading"
    TRANSCRIBING = "transcribing"
    EXTRACTING_FRAMES = "extracting_frames"
    ANALYZING = "analyzing"
    RENDERING = "rendering"


class JobError(BaseModel):
    code: str
    message: str


class StageTiming(BaseModel):
    started_at: datetime
    finished_at: datetime | None = None


class Job(BaseModel):
    schema_version: int = 1
    id: str
    input: str
    url: str
    platform: Platform
    status: JobStatus = JobStatus.QUEUED
    stage: JobStage | None = None
    progress: int = 0  # 0-100
    stage_message: str = ""
    error: JobError | None = None
    meta: VideoMeta | None = None
    stage_timings: dict[str, StageTiming] = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    video_type: str | None = None  # 完成后填，列表展示用
    recommendation: str | None = None
    # 本任务使用的分析模型；老任务没有该字段时为 None，运行时用配置默认值
    llm_provider: LlmProvider | None = None
    # 由「重新分析」产生的任务：最初那个任务的 ID（可能已被删除，只作为版本组标识）
    source_job_id: str | None = None


class CancelToken:
    """线程安全的取消标记。各阶段在可中断点调用 raise_if_cancelled()。"""

    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise JobCancelled()


# 阶段内进度回调：fraction 为 0.0-1.0 的阶段内完成度，message 为给用户看的中文说明。
ProgressCallback = Callable[[float, str], None]


def format_timestamp(seconds: float) -> str:
    """秒 → mm:ss；超过一小时为 h:mm:ss。"""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def timestamp_url(meta: VideoMeta, seconds: float) -> str | None:
    """返回跳转到视频指定时刻的链接；平台不支持时返回 None。"""
    if meta.platform != Platform.YOUTUBE:
        return None
    parts = urlsplit(meta.url)
    query = [(k, v) for k, v in parse_qsl(parts.query) if k != "t"]
    query.append(("t", f"{max(0, int(seconds))}s"))
    return urlunsplit(parts._replace(query=urlencode(query)))
