"""测试 fixtures：假实现，不触网、不下载模型。"""

from datetime import datetime
from pathlib import Path

import pytest

from vidlens.analysis_schema import (
    ContentAnalysis,
    Recommendation,
    VideoAnalysis,
    VideoType,
)
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Frame,
    Platform,
    ProgressCallback,
    ResolvedLink,
    Transcript,
    TranscriptSource,
    VideoMeta,
)

# ── 假实现 ─────────────────────────────────────────────────────────────


class FakeVideoSource:
    """假 VideoSource：立即返回固定 meta。"""

    def __init__(
        self,
        video_file: Path | None = None,
        cancel_on_download: bool = False,
        raise_on_resolve: Exception | None = None,
    ) -> None:
        self._video_file = video_file
        self._cancel_on_download = cancel_on_download
        self._raise_on_resolve = raise_on_resolve

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        if self._raise_on_resolve is not None:
            raise self._raise_on_resolve
        return VideoMeta(
            url=link.url,
            platform=link.platform,
            video_id="test123",
            title="测试视频",
            duration_s=60.0,
        )

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        cancel.raise_if_cancelled()
        progress(0.5, "下载中…")
        if self._cancel_on_download:
            cancel.cancel()
            cancel.raise_if_cancelled()
        video_path = dest_dir / "video.mp4"
        if self._video_file and self._video_file.exists():
            import shutil

            shutil.copy(self._video_file, video_path)
        else:
            video_path.write_bytes(b"fake video data")
        progress(1.0, "下载完成")
        return DownloadedMedia(video_path=video_path)


class FakeTranscriber:
    """假 Transcriber。"""

    def transcribe(
        self,
        media: DownloadedMedia,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> Transcript:
        cancel.raise_if_cancelled()
        progress(1.0, "转写完成")
        return Transcript(source=TranscriptSource.NONE)


class FakeFrameExtractor:
    """假 FrameExtractor。"""

    def extract(
        self,
        video_path: Path,
        frames_dir: Path,
        duration_s: float | None,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> list[Frame]:
        cancel.raise_if_cancelled()
        progress(1.0, "截帧完成")
        return []


class FakeAnalyzer:
    """假 Analyzer：返回固定分析结果。"""

    def __init__(self, raise_error: Exception | None = None) -> None:
        self._raise_error = raise_error

    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
        *,
        cancel: CancelToken | None = None,
    ) -> VideoAnalysis:
        if self._raise_error is not None:
            raise self._raise_error
        return VideoAnalysis(
            video_type=VideoType.CONTENT,
            confidence=0.9,
            type_reason="测试",
            recommendation=Recommendation.CONTENT_SUMMARY,
            recommendation_reason="测试",
            summary="测试摘要",
            project=None,
            content=ContentAnalysis(
                one_liner="测试",
                core_views=[],
                key_points=[],
                quotes=[],
                audience=[],
                worth_deeper="是",
                extensions=[],
            ),
        )


class FakeReportRenderer:
    """假 ReportRenderer：写出一个空 report.md。"""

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
        report_dir = job_dir / "report"
        report_dir.mkdir(parents=True, exist_ok=True)
        report_path = report_dir / "report.md"
        report_path.write_text(
            f"# 测试报告\n\n测试内容\n\n分析模型：{analyzed_by}", encoding="utf-8"
        )
        return report_path


class FakeLinkParser:
    """假 LinkParser：识别 youtube/x 链接。"""

    def __call__(self, text: str) -> ResolvedLink:
        import re

        yt = re.search(r"https?://(?:www\.)?(?:youtube\.com|youtu\.be)/\S+", text)
        if yt:
            return ResolvedLink(url=yt.group(), platform=Platform.YOUTUBE)
        xt = re.search(r"https?://(?:www\.)?x\.com/\S+", text)
        if xt:
            return ResolvedLink(url=xt.group(), platform=Platform.X)
        # 检测不支持的平台
        if "douyin" in text or "tiktok" in text:
            raise VidLensError(ErrorCode.PLATFORM_NOT_SUPPORTED_YET, "暂不支持该平台")
        raise VidLensError(ErrorCode.UNSUPPORTED_URL, "无法识别视频链接")


# ── Fixtures ──────────────────────────────────────────────────────────


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data")


@pytest.fixture
def store(settings: Settings) -> JobStore:
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    return JobStore(settings.jobs_dir)


@pytest.fixture
def fake_source() -> FakeVideoSource:
    return FakeVideoSource()


@pytest.fixture
def fake_pipeline(settings: Settings) -> Pipeline:
    return Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )


@pytest.fixture
def fake_manager(settings: Settings, store: JobStore, fake_pipeline: Pipeline) -> JobManager:
    manager = JobManager(
        settings=settings,
        store=store,
        pipeline=fake_pipeline,
        link_parser=FakeLinkParser(),
    )
    return manager
