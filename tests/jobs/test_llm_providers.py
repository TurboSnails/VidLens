"""任务按各自的分析模型运行（design D6）与换模型重试（analysis-jobs「任务的分析模型」）。"""

from __future__ import annotations

from pathlib import Path

from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Frame,
    JobStatus,
    LlmProvider,
    Platform,
    ProgressCallback,
    ResolvedLink,
    Transcript,
    VideoMeta,
)
from vidlens.stages import Analyzer

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

YT_URL = "https://www.youtube.com/watch?v=abc"


class _CountingSource(FakeVideoSource):
    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        self.downloads += 1
        return super().download(meta, dest_dir, progress, cancel)


class _Recorder:
    """记录各分析器被调用的顺序。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def analyzer(self, name: str, fail: bool = False) -> Analyzer:
        recorder = self
        inner = FakeAnalyzer(
            raise_error=VidLensError(ErrorCode.LLM_ERROR, f"{name} 失败") if fail else None
        )

        class _Named:
            def analyze(
                self,
                meta: VideoMeta,
                transcript: Transcript,
                frames: list[Frame],
                job_dir: Path,
                *,
                cancel: CancelToken | None = None,
            ) -> VideoAnalysis:
                recorder.calls.append(name)
                return inner.analyze(meta, transcript, frames, job_dir, cancel=cancel)

        return _Named()


def _manager(
    settings: Settings,
    store: JobStore,
    recorder: _Recorder,
    source: FakeVideoSource | None = None,
    fail: frozenset[LlmProvider] = frozenset(),
) -> JobManager:
    analyzers = {p: recorder.analyzer(p.value, fail=p in fail) for p in LlmProvider}
    pipeline = Pipeline(
        settings=settings,
        source=source or FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=recorder.analyzer("fallback"),
        renderer=FakeReportRenderer(),
        analyzers=analyzers,
    )
    return JobManager(settings, store, pipeline, FakeLinkParser())


def _run(manager: JobManager, action: object) -> None:
    manager.start()
    try:
        assert callable(action)
        action()
        assert manager.wait_idle(timeout=10)
    finally:
        manager.stop()


def test_default_provider_is_codex(settings: Settings, store: JobStore) -> None:
    """Scenario: 默认用 Codex"""
    rec = _Recorder()
    manager = _manager(settings, store, rec)
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL).id))
    job = store.get(holder["id"])
    assert job.llm_provider == LlmProvider.CODEX
    assert job.status == JobStatus.DONE
    assert rec.calls == ["codex"]


def test_submit_with_provider(settings: Settings, store: JobStore) -> None:
    rec = _Recorder()
    manager = _manager(settings, store, rec)
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL, LlmProvider.GEMINI).id))
    assert store.get(holder["id"]).llm_provider == LlmProvider.GEMINI
    assert rec.calls == ["gemini"]


def test_default_from_settings(settings: Settings, store: JobStore) -> None:
    rec = _Recorder()
    claude_settings = settings.model_copy(update={"llm_provider": LlmProvider.CLAUDE})
    manager = _manager(claude_settings, store, rec)
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL).id))
    assert store.get(holder["id"]).llm_provider == LlmProvider.CLAUDE
    assert rec.calls == ["claude"]


def test_retry_with_other_provider_reuses_work(settings: Settings, store: JobStore) -> None:
    """Scenario: 换模型重试：不再下载，直接用新模型分析"""
    rec = _Recorder()
    source = _CountingSource()
    manager = _manager(settings, store, rec, source=source, fail=frozenset({LlmProvider.CLAUDE}))
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL, LlmProvider.CLAUDE).id))
    job_id = holder["id"]
    failed = store.get(job_id)
    assert failed.status == JobStatus.FAILED
    assert failed.error is not None and "claude 失败" in failed.error.message

    manager2 = _manager(settings, store, rec, source=source, fail=frozenset({LlmProvider.CLAUDE}))
    _run(manager2, lambda: manager2.retry(job_id, LlmProvider.CODEX))
    done = store.get(job_id)
    assert done.status == JobStatus.DONE
    assert done.llm_provider == LlmProvider.CODEX
    assert rec.calls == ["claude", "codex"]
    assert source.downloads == 1  # 下载只做了一次


def test_retry_without_provider_keeps_original(settings: Settings, store: JobStore) -> None:
    """Scenario: 重试不带请求体：仍用原来的模型"""
    rec = _Recorder()
    manager = _manager(settings, store, rec, fail=frozenset({LlmProvider.GEMINI}))
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL, LlmProvider.GEMINI).id))
    _run(manager, lambda: manager.retry(holder["id"]))
    assert store.get(holder["id"]).llm_provider == LlmProvider.GEMINI
    assert rec.calls == ["gemini", "gemini"]


def test_old_job_without_provider_uses_default(settings: Settings, store: JobStore) -> None:
    """Scenario: 老任务没有分析模型字段：重试时用配置默认值"""
    job = store.create(YT_URL, ResolvedLink(url=YT_URL, platform=Platform.YOUTUBE))
    job.status = JobStatus.FAILED
    store.save(job)
    assert store.get(job.id).llm_provider is None

    rec = _Recorder()
    manager = _manager(settings, store, rec)
    _run(manager, lambda: manager.retry(job.id))
    assert store.get(job.id).llm_provider == LlmProvider.CODEX
    assert rec.calls == ["codex"]


def test_pipeline_falls_back_to_single_analyzer(settings: Settings, store: JobStore) -> None:
    """没有提供映射时，所有模型都用 analyzer 参数（现有构造方式不变）"""
    rec = _Recorder()
    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=rec.analyzer("only"),
        renderer=FakeReportRenderer(),
    )
    manager = JobManager(settings, store, pipeline, FakeLinkParser())
    _run(manager, lambda: manager.submit(YT_URL, LlmProvider.GEMINI))
    assert rec.calls == ["only"]


def test_stage_message_names_provider(settings: Settings, store: JobStore) -> None:
    """分析阶段的进度消息写明使用的模型"""
    seen: list[str] = []

    class _Peek:
        def analyze(
            self,
            meta: VideoMeta,
            transcript: Transcript,
            frames: list[Frame],
            job_dir: Path,
            *,
            cancel: CancelToken | None = None,
        ) -> VideoAnalysis:
            seen.append(store.get(job_dir.name).stage_message)
            return FakeAnalyzer().analyze(meta, transcript, frames, job_dir, cancel=cancel)

    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
        analyzers={LlmProvider.GEMINI: _Peek()},
    )
    manager = JobManager(settings, store, pipeline, FakeLinkParser())
    _run(manager, lambda: manager.submit(YT_URL, LlmProvider.GEMINI))
    assert seen == ["正在用 Gemini 分析…"]


def test_report_gets_analysis_label(settings: Settings, store: JobStore) -> None:
    """Scenario: 头部写明分析模型：流水线把显示名传给文档渲染"""
    rec = _Recorder()
    manager = _manager(settings, store, rec)
    holder: dict[str, str] = {}
    _run(manager, lambda: holder.update(id=manager.submit(YT_URL, LlmProvider.GEMINI).id))
    report = (store.job_dir(holder["id"]) / "report" / "report.md").read_text(encoding="utf-8")
    assert "分析模型：Gemini（gemini-3.8-flash）" in report


def test_analysis_label_names() -> None:
    from vidlens.jobs.pipeline import _analysis_label

    s = Settings()
    assert _analysis_label(LlmProvider.CODEX, s) == "Codex"
    assert _analysis_label(LlmProvider.GEMINI, s) == "Gemini（gemini-3.8-flash）"
    assert _analysis_label(LlmProvider.CLAUDE, s) == "Claude（claude-opus-5-5）"
    custom = Settings(codex_model="gpt-x", gemini_model="g-y", model="c-z")
    assert _analysis_label(LlmProvider.CODEX, custom) == "Codex（gpt-x）"
    assert _analysis_label(LlmProvider.GEMINI, custom) == "Gemini（g-y）"
    assert _analysis_label(LlmProvider.CLAUDE, custom) == "Claude（c-z）"
