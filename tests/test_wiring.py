from pathlib import Path

from vidlens.analysis.analyzer import ClaudeAnalyzer
from vidlens.config import Settings
from vidlens.jobs.manager import JobManager
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.media.transcribe import MediaTranscriber
from vidlens.models import Platform
from vidlens.report.export import MarkdownReportExporter
from vidlens.report.markdown import MarkdownReportRenderer
from vidlens.sources.local import LocalFileSource
from vidlens.sources.routing import RoutingSource
from vidlens.sources.url import parse_input
from vidlens.sources.weixin_channels import WeixinChannelsSource
from vidlens.sources.ytdlp import YtDlpSource
from vidlens.wiring import build_exporter, build_manager


def test_build_manager_wires_routing_source(tmp_path: Path) -> None:
    """wiring 现在使用 RoutingSource，不再直接使用 YtDlpSource"""
    manager = build_manager(Settings(data_dir=tmp_path))
    assert isinstance(manager, JobManager)
    pipeline = manager._pipeline
    assert isinstance(pipeline._source, RoutingSource)


def test_build_manager_routing_has_local(tmp_path: Path) -> None:
    """RoutingSource 包含 LOCAL → LocalFileSource 映射"""
    manager = build_manager(Settings(data_dir=tmp_path))
    routing = manager._pipeline._source
    assert isinstance(routing, RoutingSource)
    assert Platform.LOCAL in routing._mapping
    assert isinstance(routing._mapping[Platform.LOCAL], LocalFileSource)


def test_build_manager_routing_has_youtube(tmp_path: Path) -> None:
    """RoutingSource 包含 YOUTUBE → YtDlpSource 映射"""
    manager = build_manager(Settings(data_dir=tmp_path))
    routing = manager._pipeline._source
    assert isinstance(routing, RoutingSource)
    assert Platform.YOUTUBE in routing._mapping
    assert isinstance(routing._mapping[Platform.YOUTUBE], YtDlpSource)


def test_build_manager_routes_weixin_channels_to_bilibili(tmp_path: Path) -> None:
    routing = build_manager(Settings(data_dir=tmp_path))._pipeline._source
    assert isinstance(routing, RoutingSource)
    source = routing._mapping[Platform.WEIXIN_CHANNELS]
    assert isinstance(source, WeixinChannelsSource)
    assert source._bilibili is routing._mapping[Platform.BILIBILI]


def test_build_manager_wires_real_stages(tmp_path: Path) -> None:
    manager = build_manager(Settings(data_dir=tmp_path))
    assert isinstance(manager, JobManager)
    pipeline = manager._pipeline
    assert isinstance(pipeline._source, RoutingSource)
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
