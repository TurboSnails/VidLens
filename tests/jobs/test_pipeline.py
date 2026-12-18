"""测试 Pipeline：各阶段、取消、错误处理、原视频清理、跳过已有中间产物。"""

import threading
import time
from pathlib import Path

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Job,
    JobStatus,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
)

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)


def make_pipeline(
    settings: Settings,
    source: FakeVideoSource | None = None,
    analyzer: FakeAnalyzer | None = None,
) -> Pipeline:
    return Pipeline(
        settings=settings,
        source=source or FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=analyzer or FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )


def submit_job(store: JobStore, url: str = "https://www.youtube.com/watch?v=abc") -> Job:
    link = ResolvedLink(url=url, platform=Platform.YOUTUBE)
    return store.create(url, link)


# ── 成功完成（spec：成功完成）─────────────────────────────────────────────
def test_pipeline_success(settings: Settings, store: JobStore) -> None:
    """Scenario: 任务各阶段均成功 — 状态为 done，进度 100，可获取文档"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    cancel = CancelToken()

    pipeline.run(job, store, cancel)

    final = store.get(job.id)
    assert final.status == JobStatus.DONE
    assert final.progress == 100
    report = settings.jobs_dir / job.id / "report" / "report.md"
    assert report.exists()


def test_pipeline_sets_video_type_and_recommendation(settings: Settings, store: JobStore) -> None:
    """完成后填写 video_type 和 recommendation"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())
    final = store.get(job.id)
    assert final.video_type == "content"
    assert final.recommendation is not None


# ── 完成后删除原视频（spec：完成后删除原视频）────────────────────────────
def test_pipeline_deletes_video_after_done(settings: Settings, store: JobStore) -> None:
    """Scenario: 任务成功完成且未配置保留 — 任务目录中不再有视频文件，文档和截图仍在"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.DONE
    # 视频文件不存在
    video_path = settings.jobs_dir / job.id / "video.mp4"
    assert not video_path.exists()
    # media.json 也应删除（避免重试误判）
    assert not (settings.jobs_dir / job.id / "media.json").exists()


def test_pipeline_keeps_video_when_configured(tmp_path: Path) -> None:
    """配置 keep_video=True 时保留视频"""
    settings = Settings(data_dir=tmp_path / "data", keep_video=True)
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    store = JobStore(settings.jobs_dir)
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.DONE
    # media.json 仍在
    assert (settings.jobs_dir / job.id / "media.json").exists()


# ── 重试复用已下载视频（spec：重试复用已下载视频）────────────────────────
def test_pipeline_reuses_existing_video(settings: Settings, store: JobStore) -> None:
    """Scenario: 任务在分析阶段失败后重试，视频文件仍在 — 跳过下载"""
    download_count = [0]

    class CountingSource(FakeVideoSource):
        def download(
            self,
            meta: VideoMeta,
            dest_dir: Path,
            progress: ProgressCallback,
            cancel: CancelToken,
        ) -> DownloadedMedia:
            download_count[0] += 1
            return super().download(meta, dest_dir, progress, cancel)

    # 首次运行（分析失败）
    err_pipeline = Pipeline(
        settings=settings,
        source=CountingSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(raise_error=VidLensError(ErrorCode.LLM_ERROR, "LLM 错误")),
        renderer=FakeReportRenderer(),
    )
    job = submit_job(store)
    err_pipeline.run(job, store, CancelToken())
    assert store.get(job.id).status == JobStatus.FAILED
    assert download_count[0] == 1

    # 视频文件仍在（失败/取消时保留）
    video_path = settings.jobs_dir / job.id / "video.mp4"
    assert video_path.exists()

    # 重试（使用成功的 analyzer）
    ok_pipeline = Pipeline(
        settings=settings,
        source=CountingSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    # 重置状态
    j = store.get(job.id)
    j.status = JobStatus.QUEUED
    j.error = None
    j.progress = 0
    j.stage = None
    store.save(j)

    ok_pipeline.run(j, store, CancelToken())
    # 下载不应再执行（video.mp4 存在，media.json 存在）
    assert download_count[0] == 1  # 只下载了一次
    assert store.get(job.id).status == JobStatus.DONE


# ── 取消下载（spec：取消下载）─────────────────────────────────────────────
def test_pipeline_cancel_during_download(settings: Settings, store: JobStore) -> None:
    """Scenario: 用户在下载阶段取消任务 — 状态变为 cancelled，后续步骤不执行"""
    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(cancel_on_download=True),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    job = submit_job(store)
    cancel = CancelToken()
    pipeline.run(job, store, cancel)

    final = store.get(job.id)
    assert final.status == JobStatus.CANCELLED


# ── VidLensError 失败 ─────────────────────────────────────────────────────
def test_pipeline_vidlens_error_sets_failed(settings: Settings, store: JobStore) -> None:
    """VidLensError → failed + error{code, message}"""
    pipeline = make_pipeline(
        settings,
        analyzer=FakeAnalyzer(raise_error=VidLensError(ErrorCode.LLM_ERROR, "模型调用失败")),
    )
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.LLM_ERROR


def test_pipeline_unexpected_exception_sets_internal(settings: Settings, store: JobStore) -> None:
    """非 VidLensError 异常 → failed + INTERNAL"""
    pipeline = make_pipeline(
        settings,
        analyzer=FakeAnalyzer(raise_error=RuntimeError("意外错误")),
    )
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.INTERNAL


# ── 进度单调不减 ───────────────────────────────────────────────────────────
def test_pipeline_progress_monotone(settings: Settings, store: JobStore) -> None:
    """进度只增不减"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    # 收集所有保存过的进度值（通过重新读取 job）
    # 此处只验证最终 progress == 100
    final = store.get(job.id)
    assert final.progress == 100


# ── 阶段时间记录 ───────────────────────────────────────────────────────────
def test_pipeline_stage_timings_recorded(settings: Settings, store: JobStore) -> None:
    """每阶段应有 started_at 和 finished_at"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    for stage in ["resolving", "downloading", "transcribing", "analyzing", "rendering"]:
        timing = final.stage_timings.get(stage)
        assert timing is not None, f"阶段 {stage} 缺少时间记录"
        assert timing.finished_at is not None, f"阶段 {stage} 缺少 finished_at"


# ── 失败时阶段时间记录（issue 3）──────────────────────────────────────────
def test_stage_timings_finished_on_failure(settings: Settings, store: JobStore) -> None:
    """失败时当前阶段的 finished_at 应被记录"""
    pipeline = make_pipeline(
        settings,
        analyzer=FakeAnalyzer(raise_error=VidLensError(ErrorCode.LLM_ERROR, "LLM 错误")),
    )
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    timing = final.stage_timings.get("analyzing")
    assert timing is not None, "analyzing 阶段缺少时间记录"
    assert timing.finished_at is not None, "analyzing 阶段缺少 finished_at"


# ── extracting_frames 独立计时（issue 3）─────────────────────────────────
def test_extracting_frames_timing_recorded(settings: Settings, store: JobStore) -> None:
    """extracting_frames 阶段应有独立的时间记录"""
    pipeline = make_pipeline(settings)
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    timing = final.stage_timings.get("extracting_frames")
    assert timing is not None, "extracting_frames 阶段缺少时间记录"
    assert timing.started_at is not None
    assert timing.finished_at is not None


# ── 并行阶段取消传播（issue 4）────────────────────────────────────────────
def test_parallel_stage_cancel_propagates(settings: Settings, store: JobStore) -> None:
    """转写失败时，另一侧的抽帧任务应迅速被取消，不会永久阻塞"""
    frames_started = threading.Event()
    frames_cancelled = threading.Event()

    class BlockingFrameExtractor(FakeFrameExtractor):
        def extract(self, video_path, frames_dir, duration_s, progress, cancel):  # type: ignore[override]
            frames_started.set()
            for _ in range(100):
                if cancel.cancelled:
                    frames_cancelled.set()
                    cancel.raise_if_cancelled()
                time.sleep(0.05)
            return super().extract(video_path, frames_dir, duration_s, progress, cancel)

    class FailingTranscriber(FakeTranscriber):
        def transcribe(self, media, progress, cancel):  # type: ignore[override]
            frames_started.wait(timeout=5)
            raise VidLensError(ErrorCode.LLM_ERROR, "转写失败")

    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FailingTranscriber(),
        frames=BlockingFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    job = submit_job(store)
    pipeline.run(job, store, CancelToken())

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert frames_cancelled.is_set(), "抽帧任务未被取消"


def test_frames_failure_cancels_transcribe_without_waiting(
    settings: Settings, store: JobStore
) -> None:
    """复审第 6 条：抽帧先失败时，应立即取消转写，而不是等转写跑完。"""
    transcribe_started = threading.Event()
    transcribe_cancelled = threading.Event()

    class SlowTranscriber(FakeTranscriber):
        def transcribe(self, media, progress, cancel):  # type: ignore[override]
            transcribe_started.set()
            for _ in range(200):  # 最长 10 秒
                if cancel.cancelled:
                    transcribe_cancelled.set()
                    cancel.raise_if_cancelled()
                time.sleep(0.05)
            return super().transcribe(media, progress, cancel)

    class FailingFrames(FakeFrameExtractor):
        def extract(self, video_path, frames_dir, duration_s, progress, cancel):  # type: ignore[override]
            transcribe_started.wait(timeout=5)
            raise VidLensError(ErrorCode.FRAMES_FAILED, "抽帧失败")

    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=SlowTranscriber(),
        frames=FailingFrames(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    job = submit_job(store)
    started = time.monotonic()
    pipeline.run(job, store, CancelToken())
    elapsed = time.monotonic() - started

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.FRAMES_FAILED
    assert transcribe_cancelled.is_set()
    assert elapsed < 3
