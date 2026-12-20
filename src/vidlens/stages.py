"""流水线各阶段的接口（Protocol）。各泳道实现这些接口，jobs/pipeline.py 只依赖接口。

契约文件：只由 Orchestrator 修改，其他模块只读。
"""

from datetime import datetime
from pathlib import Path
from typing import Protocol

from vidlens.analysis_schema import VideoAnalysis
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Frame,
    ProgressCallback,
    ResolvedLink,
    Transcript,
    VideoMeta,
)


class LinkParser(Protocol):
    def __call__(self, text: str) -> ResolvedLink:
        """从用户输入识别受支持链接；失败抛 VidLensError（INVALID_INPUT / UNSUPPORTED_URL /
        PLATFORM_NOT_SUPPORTED_YET）。不得发起网络请求。"""
        ...


class VideoSource(Protocol):
    def resolve(self, link: ResolvedLink) -> VideoMeta:
        """解析元数据并检查时长上限；失败抛 VidLensError。"""
        ...

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        """下载视频（含音轨）与人工字幕到 dest_dir；取消时抛 JobCancelled 并清理不完整文件。"""
        ...


class Transcriber(Protocol):
    def transcribe(
        self,
        media: DownloadedMedia,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> Transcript:
        """字幕优先，否则语音识别。无语音时返回 source=none 的空转写。"""
        ...


class FrameExtractor(Protocol):
    def extract(
        self,
        video_path: Path,
        frames_dir: Path,
        duration_s: float | None,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> list[Frame]:
        """输出图片到 frames_dir，返回按时间排序、编号 F01… 的截图；
        Frame.path 相对 frames_dir 的父目录（任务目录），如 "frames/F01.jpg"。"""
        ...


class Analyzer(Protocol):
    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
        *,
        cancel: CancelToken | None = None,
    ) -> VideoAnalysis:
        """调用多模态模型并完成结果校验与后处理；失败抛 VidLensError。

        cancel 为任务的取消令牌：能中断的实现（如 Codex 子进程）在取消时结束调用并抛
        JobCancelled；不能中断的实现至少在发请求前检查一次。不得写入 job_dir。"""
        ...


class ReportRenderer(Protocol):
    def render(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        analysis: VideoAnalysis,
        job_dir: Path,
        analyzed_at: datetime,
        analyzed_by: str | None = None,
    ) -> Path:
        """写出 job_dir/report/report.md 与 job_dir/report/images/，返回 report.md 路径。

        analyzed_by：分析模型显示名（如「Gemini（gemini-3.8-flash）」），None 时不写。"""
        ...


class ReportExporter(Protocol):
    def preview_html(self, markdown: str, job_id: str) -> str:
        """把 report.md 渲染为安全 HTML（禁用原始 HTML），图片地址改写为
        /api/jobs/{job_id}/files/report/images/<文件名>。"""
        ...

    def zip_bytes(self, job_dir: Path) -> bytes:
        """把 job_dir/report/（report.md + images/）打包为 zip，返回字节。"""
        ...
