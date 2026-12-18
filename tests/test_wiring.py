from pathlib import Path

from vidlens.analysis.analyzer import ClaudeAnalyzer
from vidlens.config import Settings
from vidlens.jobs.manager import JobManager
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.media.transcribe import MediaTranscriber
from vidlens.report.export import MarkdownReportExporter
from vidlens.report.markdown import MarkdownReportRenderer
from vidlens.sources.url import parse_input
from vidlens.sources.ytdlp import YtDlpSource
from vidlens.wiring import build_exporter, build_manager


def test_build_manager_wires_real_stages(tmp_path: Path) -> None:
    manager = build_manager(Settings(data_dir=tmp_path))
    assert isinstance(manager, JobManager)
    pipeline = manager._pipeline
    assert isinstance(pipeline._source, YtDlpSource)
    assert isinstance(pipeline._transcriber, MediaTranscriber)
    assert isinstance(pipeline._frames, FfmpegFrameExtractor)
    assert isinstance(pipeline._analyzer, ClaudeAnalyzer)
    assert isinstance(pipeline._renderer, MarkdownReportRenderer)
    assert manager._link_parser is parse_input


def test_build_manager_creates_jobs_dir(tmp_path: Path) -> None:
    build_manager(Settings(data_dir=tmp_path / "nested"))
    assert (tmp_path / "nested" / "jobs").is_dir()


def test_build_exporter() -> None:
    assert isinstance(build_exporter(), MarkdownReportExporter)
