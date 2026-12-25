"""依赖装配：把各阶段的真实实现接入流水线与任务管理器。"""

from vidlens.analysis.analyzer import ClaudeAnalyzer
from vidlens.analysis.codex import CodexAnalyzer
from vidlens.analysis.gemini import GeminiAnalyzer
from vidlens.config import Settings
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.media.transcribe import MediaTranscriber
from vidlens.models import LlmProvider, Platform
from vidlens.report.export import MarkdownReportExporter
from vidlens.report.markdown import MarkdownReportRenderer
from vidlens.sources.local import LocalFileSource
from vidlens.sources.routing import RoutingSource
from vidlens.sources.url import parse_input
from vidlens.sources.weixin_channels import WeixinChannelsSource
from vidlens.sources.ytdlp import YtDlpSource
from vidlens.stages import Analyzer, ReportExporter


def build_manager(settings: Settings) -> JobManager:
    """构建包含所有真实依赖的 JobManager（未启动，由 API 的 lifespan 启动）。"""
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    ytdlp_source = YtDlpSource(settings)
    local_source = LocalFileSource(settings)
    routing = RoutingSource(
        {
            Platform.YOUTUBE: ytdlp_source,
            Platform.X: ytdlp_source,
            Platform.DOUYIN: ytdlp_source,
            Platform.BILIBILI: ytdlp_source,
            Platform.WEIXIN_CHANNELS: WeixinChannelsSource(ytdlp_source),
            Platform.LOCAL: local_source,
        }
    )
    claude = ClaudeAnalyzer(settings)
    analyzers: dict[LlmProvider, Analyzer] = {
        LlmProvider.CLAUDE: claude,
        LlmProvider.CODEX: CodexAnalyzer(settings),
        LlmProvider.GEMINI: GeminiAnalyzer(settings),
    }
    pipeline = Pipeline(
        settings,
        source=routing,
        transcriber=MediaTranscriber(settings),
        frames=FfmpegFrameExtractor(settings),
        analyzer=claude,
        renderer=MarkdownReportRenderer(),
        analyzers=analyzers,
    )
    return JobManager(settings, JobStore(settings.jobs_dir), pipeline, parse_input)


def build_exporter() -> ReportExporter:
    return MarkdownReportExporter()
