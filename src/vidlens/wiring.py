"""依赖装配：把各阶段的真实实现接入流水线与任务管理器。"""

from vidlens.analysis.analyzer import ClaudeAnalyzer
from vidlens.config import Settings
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.media.transcribe import MediaTranscriber
from vidlens.report.export import MarkdownReportExporter
from vidlens.report.markdown import MarkdownReportRenderer
from vidlens.sources.url import parse_input
from vidlens.sources.ytdlp import YtDlpSource
from vidlens.stages import ReportExporter


def build_manager(settings: Settings) -> JobManager:
    """构建包含所有真实依赖的 JobManager（未启动，由 API 的 lifespan 启动）。"""
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    pipeline = Pipeline(
        settings,
        source=YtDlpSource(settings),
        transcriber=MediaTranscriber(settings),
        frames=FfmpegFrameExtractor(settings),
        analyzer=ClaudeAnalyzer(settings),
        renderer=MarkdownReportRenderer(),
    )
    return JobManager(settings, JobStore(settings.jobs_dir), pipeline, parse_input)


def build_exporter() -> ReportExporter:
    return MarkdownReportExporter()
