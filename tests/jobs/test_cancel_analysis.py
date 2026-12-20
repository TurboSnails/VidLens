"""分析阶段取消（cancel-analysis）。

Spec 场景覆盖（analysis-jobs「取消任务」）：
- 取消分析中的任务：约 1 秒内 cancelled，analyzing 有结束时间，无 analysis.json / report.md，
  下一个任务随即开始
- 被放弃的调用稍后返回：结果或错误被丢弃，任务保持 cancelled
- 服务停止时正在分析：failed / INTERRUPTED
- 取消后重试：复用媒体、转写、截图，直接分析
"""

import threading
import time
from pathlib import Path

import pytest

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
    JobStage,
    JobStatus,
    ProgressCallback,
    Transcript,
    VideoMeta,
)

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

YT_URL = "https://www.youtube.com/watch?v=abc123"


class BlockingAnalyzer:
    """第一次调用阻塞到 release 被置位（不看取消令牌，模拟无法中断的 HTTP 请求）；
    之后的调用立即返回。release 后按 outcome 返回结果或抛错。"""

    def __init__(self, outcome: Exception | None = None) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.calls = 0
        self.cancel_seen: list[CancelToken | None] = []
        self._outcome = outcome

    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
        *,
        cancel: CancelToken | None = None,
    ) -> VideoAnalysis:
        self.calls += 1
        self.cancel_seen.append(cancel)
        if self.calls == 1:
            self.started.set()
            self.release.wait(timeout=30)
            self.finished.set()
            if self._outcome is not None:
                raise self._outcome
        return FakeAnalyzer().analyze(meta, transcript, frames, job_dir)


class CountingSource(FakeVideoSource):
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


def _manager(
    settings: Settings,
    store: JobStore,
    analyzer: object,
    source: FakeVideoSource | None = None,
) -> JobManager:
    pipeline = Pipeline(
        settings=settings,
        source=source or FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=analyzer,  # type: ignore[arg-type]
        renderer=FakeReportRenderer(),
    )
    return JobManager(
        settings=settings, store=store, pipeline=pipeline, link_parser=FakeLinkParser()
    )


def _wait_status(store: JobStore, job_id: str, status: JobStatus, timeout: float) -> float:
    """等任务进入 status，返回耗时（秒）；超时则失败。"""
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if store.get(job_id).status == status:
            return time.monotonic() - start
        time.sleep(0.02)
    pytest.fail(f"{timeout}s 内任务未变为 {status}，当前 {store.get(job_id).status}")


def test_cancel_during_analysis(settings: Settings, store: JobStore) -> None:
    """Scenario: 取消分析中的任务"""
    analyzer = BlockingAnalyzer()
    manager = _manager(settings, store, analyzer)
    manager.start()
    try:
        job = manager.submit(YT_URL)
        nxt = manager.submit(YT_URL)
        assert analyzer.started.wait(timeout=5)
        assert store.get(job.id).stage == JobStage.ANALYZING

        manager.cancel(job.id)
        # 规范为「约 1 秒」；轮询间隔 0.2 秒，留余量给慢 CI
        elapsed = _wait_status(store, job.id, JobStatus.CANCELLED, timeout=3.0)
        assert elapsed < 2.0, f"取消耗时 {elapsed:.2f}s"

        final = store.get(job.id)
        assert final.error is None
        analyzing = final.stage_timings[JobStage.ANALYZING]
        assert analyzing.finished_at is not None
        job_dir = settings.jobs_dir / job.id
        assert not (job_dir / "analysis.json").exists()
        assert not (job_dir / "report.md").exists()

        # 第一个调用仍被阻塞，下一个任务已经开始并完成
        _wait_status(store, nxt.id, JobStatus.DONE, timeout=5)
        assert not analyzer.finished.is_set()
    finally:
        analyzer.release.set()
        manager.stop()


def test_analyzer_receives_cancel_token(settings: Settings, store: JobStore) -> None:
    """流水线把任务的取消令牌传给分析器（Codex 用它结束子进程）。"""
    analyzer = BlockingAnalyzer()
    analyzer.calls = 1  # 跳过阻塞
    manager = _manager(settings, store, analyzer)
    manager.start()
    try:
        job = manager.submit(YT_URL)
        _wait_status(store, job.id, JobStatus.DONE, timeout=5)
        assert isinstance(analyzer.cancel_seen[0], CancelToken)
    finally:
        manager.stop()


@pytest.mark.parametrize(
    "outcome",
    [None, VidLensError(ErrorCode.LLM_ERROR, "稍后失败")],
    ids=["late-result", "late-error"],
)
def test_abandoned_call_result_is_discarded(
    settings: Settings, store: JobStore, outcome: Exception | None
) -> None:
    """Scenario: 被放弃的调用稍后返回"""
    analyzer = BlockingAnalyzer(outcome=outcome)
    manager = _manager(settings, store, analyzer)
    manager.start()
    try:
        job = manager.submit(YT_URL)
        assert analyzer.started.wait(timeout=5)
        manager.cancel(job.id)
        _wait_status(store, job.id, JobStatus.CANCELLED, timeout=3.0)

        analyzer.release.set()
        assert analyzer.finished.wait(timeout=5)
        time.sleep(0.3)  # 给被放弃的线程留出写入的机会

        final = store.get(job.id)
        assert final.status == JobStatus.CANCELLED
        assert final.error is None
        assert not (settings.jobs_dir / job.id / "analysis.json").exists()
    finally:
        analyzer.release.set()
        manager.stop()


def test_stop_during_analysis_is_interrupted(settings: Settings, store: JobStore) -> None:
    """Scenario: 服务停止时正在分析"""
    analyzer = BlockingAnalyzer()
    manager = _manager(settings, store, analyzer)
    manager.start()
    try:
        job = manager.submit(YT_URL)
        assert analyzer.started.wait(timeout=5)
        start = time.monotonic()
        manager.stop()
        assert time.monotonic() - start < 2.0

        final = store.get(job.id)
        assert final.status == JobStatus.FAILED
        assert final.error is not None
        assert final.error.code == ErrorCode.INTERRUPTED
    finally:
        analyzer.release.set()


def test_retry_after_cancel_reuses_artifacts(settings: Settings, store: JobStore) -> None:
    """Scenario: 取消后重试"""
    analyzer = BlockingAnalyzer()
    source = CountingSource()
    manager = _manager(settings, store, analyzer, source=source)
    manager.start()
    try:
        job = manager.submit(YT_URL)
        assert analyzer.started.wait(timeout=5)
        manager.cancel(job.id)
        _wait_status(store, job.id, JobStatus.CANCELLED, timeout=3.0)
        assert source.downloads == 1

        manager.retry(job.id)
        _wait_status(store, job.id, JobStatus.DONE, timeout=5)
        assert source.downloads == 1, "重试不应重新下载"
        assert analyzer.calls == 2
    finally:
        analyzer.release.set()
        manager.stop()


def test_cancel_at_completion_does_not_write_analysis(settings: Settings, store: JobStore) -> None:
    """取消与分析完成同时发生：结果被丢弃，不写 analysis.json。"""

    class CancelThenReturn:
        def analyze(
            self,
            meta: VideoMeta,
            transcript: Transcript,
            frames: list[Frame],
            job_dir: Path,
            *,
            cancel: CancelToken | None = None,
        ) -> VideoAnalysis:
            assert cancel is not None
            cancel.cancel()  # 在主流程下一次轮询之前完成
            return FakeAnalyzer().analyze(meta, transcript, frames, job_dir)

    manager = _manager(settings, store, CancelThenReturn())
    manager.start()
    try:
        job = manager.submit(YT_URL)
        _wait_status(store, job.id, JobStatus.CANCELLED, timeout=5)
        assert not (settings.jobs_dir / job.id / "analysis.json").exists()
    finally:
        manager.stop()
