"""测试 JobManager：提交、取消、重试、服务重启恢复。"""

import threading
import time

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import JobStatus, Platform, ResolvedLink

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

YT_URL = "https://www.youtube.com/watch?v=abc123"


def build_manager(settings: Settings, store: JobStore, **kwargs: object) -> JobManager:
    pipeline = Pipeline(
        settings=settings,
        source=kwargs.get("source", FakeVideoSource()),  # type: ignore[arg-type]
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=kwargs.get("analyzer", FakeAnalyzer()),  # type: ignore[arg-type]
        renderer=FakeReportRenderer(),
    )
    return JobManager(
        settings=settings,
        store=store,
        pipeline=pipeline,
        link_parser=FakeLinkParser(),
    )


# ── 成功完成（全流程集成）──────────────────────────────────────────────────
def test_manager_submit_and_complete(fake_manager: JobManager) -> None:
    """Scenario: 成功完成 — 状态 done，进度 100"""
    fake_manager.start()
    try:
        job = fake_manager.submit(YT_URL)
        assert job.status == JobStatus.QUEUED
        assert fake_manager.wait_idle(timeout=10)
        final = fake_manager.get(job.id)
        assert final.status == JobStatus.DONE
        assert final.progress == 100
    finally:
        fake_manager.stop()


# ── 重复提交（spec：重复提交）────────────────────────────────────────────
def test_manager_duplicate_submit_creates_two_jobs(fake_manager: JobManager) -> None:
    """Scenario: 重复提交同一链接 — 创建两个独立任务"""
    fake_manager.start()
    try:
        j1 = fake_manager.submit(YT_URL)
        j2 = fake_manager.submit(YT_URL)
        assert j1.id != j2.id
        assert fake_manager.wait_idle(timeout=10)
        # 两个都应完成
        assert fake_manager.get(j1.id).status == JobStatus.DONE
        assert fake_manager.get(j2.id).status == JobStatus.DONE
    finally:
        fake_manager.stop()


# ── 取消排队中的任务（spec：取消排队中的任务）────────────────────────────
def test_cancel_queued_job(settings: Settings, store: JobStore) -> None:
    """Scenario: 取消一个 queued 任务 — 立即变为 cancelled 且不会被执行"""
    # 提交一个慢任务先占住工作线程

    slow_event = threading.Event()
    done_event = threading.Event()

    class SlowSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):
            slow_event.set()
            done_event.wait(timeout=5)
            return super().download(meta, dest_dir, progress, cancel)

    manager = build_manager(settings, store, source=SlowSource())
    manager.start()
    try:
        manager.submit(YT_URL)
        slow_event.wait(timeout=5)  # 等第一个任务开始下载

        j2 = manager.submit("https://www.youtube.com/watch?v=xyz999")
        assert store.get(j2.id).status == JobStatus.QUEUED

        cancelled = manager.cancel(j2.id)
        assert cancelled.status == JobStatus.CANCELLED

        done_event.set()  # 放行第一个任务
        assert manager.wait_idle(timeout=10)

        # j2 不应被执行
        assert store.get(j2.id).status == JobStatus.CANCELLED
    finally:
        manager.stop()


# ── 重试失败任务（spec：重试失败任务）────────────────────────────────────
def test_retry_failed_job(settings: Settings, store: JobStore) -> None:
    """Scenario: 重试 failed 任务 — 变为 queued 并重新执行"""
    manager = build_manager(
        settings,
        store,
        analyzer=FakeAnalyzer(raise_error=VidLensError(ErrorCode.LLM_ERROR, "LLM 错误")),
    )
    manager.start()
    try:
        job = manager.submit(YT_URL)
        assert manager.wait_idle(timeout=10)
        assert store.get(job.id).status == JobStatus.FAILED
    finally:
        manager.stop()

    # 换成成功的 analyzer 重试
    manager2 = build_manager(settings, store)
    manager2.start()
    try:
        retried = manager2.retry(job.id)
        assert retried.status == JobStatus.QUEUED
        assert manager2.wait_idle(timeout=10)
        assert store.get(job.id).status == JobStatus.DONE
    finally:
        manager2.stop()


# ── 服务重启（spec：服务重启）────────────────────────────────────────────
def test_service_restart_marks_running_as_failed(settings: Settings, store: JobStore) -> None:
    """Scenario: 服务在任务 running 时退出并重新启动 — 任务被标记为 failed/INTERRUPTED，可重试"""
    # 手动创建一个 running 状态的任务
    link = ResolvedLink(url=YT_URL, platform=Platform.YOUTUBE)
    job = store.create(YT_URL, link)
    job.status = JobStatus.RUNNING
    store.save(job)

    # 模拟重启：创建新的 manager
    manager = build_manager(settings, store)
    manager.start()
    try:
        # start() 会恢复中断任务
        recovered = store.get(job.id)
        assert recovered.status == JobStatus.FAILED
        assert recovered.error is not None
        assert recovered.error.code == ErrorCode.INTERRUPTED
        assert "重试" in recovered.error.message
    finally:
        manager.stop()


# ── 取消 running 任务 ─────────────────────────────────────────────────────
def test_cancel_running_job(settings: Settings, store: JobStore) -> None:
    """取消 running 任务 → 触发 CancelToken"""
    running_event = threading.Event()

    class SlowSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):
            running_event.set()
            # 等待取消
            for _ in range(50):
                cancel.raise_if_cancelled()
                time.sleep(0.05)
            return super().download(meta, dest_dir, progress, cancel)

    manager = build_manager(settings, store, source=SlowSource())
    manager.start()
    try:
        job = manager.submit(YT_URL)
        running_event.wait(timeout=5)
        manager.cancel(job.id)
        assert manager.wait_idle(timeout=10)
        assert store.get(job.id).status == JobStatus.CANCELLED
    finally:
        manager.stop()


# ── 取消终态任务 → INVALID_STATE（spec：非法状态 409）─────────────────────
def test_cancel_done_job_raises_invalid_state(fake_manager: JobManager) -> None:
    """Scenario: 取消已完成任务 → INVALID_STATE"""
    fake_manager.start()
    try:
        job = fake_manager.submit(YT_URL)
        assert fake_manager.wait_idle(timeout=10)
        with pytest.raises(VidLensError) as exc_info:
            fake_manager.cancel(job.id)
        assert exc_info.value.code == ErrorCode.INVALID_STATE
    finally:
        fake_manager.stop()


# ── 重试非终态 → INVALID_STATE ────────────────────────────────────────────
def test_retry_running_job_raises_invalid_state(settings: Settings, store: JobStore) -> None:
    """重试 running/queued 任务 → INVALID_STATE"""
    link = ResolvedLink(url=YT_URL, platform=Platform.YOUTUBE)
    job = store.create(YT_URL, link)
    job.status = JobStatus.RUNNING
    store.save(job)

    manager = build_manager(settings, store)
    # 不调 start()，直接操作
    # manager 内部不干预 store 中的 running 任务状态（start() 才会恢复）
    # 但这里 store 有个 running 任务，_recover 会改它，所以直接测
    with pytest.raises(VidLensError) as exc_info:
        manager.retry(job.id)
    assert exc_info.value.code == ErrorCode.INVALID_STATE


# ── 提交被拒 → 不建任务 ──────────────────────────────────────────────────
def test_submit_invalid_url_raises_and_no_job_created(fake_manager: JobManager) -> None:
    """提交无效 URL → 抛出 VidLensError，不建任务"""
    fake_manager.start()
    try:
        with pytest.raises(VidLensError) as exc_info:
            fake_manager.submit("不是链接")
        assert exc_info.value.code in (ErrorCode.UNSUPPORTED_URL, ErrorCode.INVALID_INPUT)
        assert len(fake_manager.list()) == 0
    finally:
        fake_manager.stop()


# ── 新增：竞态 — cancel 与工作线程领取互斥 ───────────────────────────────
def test_cancel_job_in_pickup_window_does_not_run(settings: Settings, store: JobStore) -> None:
    """
    Issue 1：工作线程在「领取任务」后、「运行 pipeline」前这个窗口被 cancel，
    任务不应真正跑起来。用 threading.Event 控制：pipeline.run() 在开始前先触发
    通知事件，主线程在此窗口 cancel，验证任务不运行。

    修复前：worker 在无锁的情况下从 store 读取 QUEUED 状态，然后运行 pipeline；
    cancel 只改了 store 里的状态但没有触发 token。
    修复后：worker 和 cancel 共用同一把锁，worker 在锁内重新确认 QUEUED 再执行。
    """
    pipeline_enter = threading.Event()  # pipeline.run 被调用时触发
    allow_pipeline = threading.Event()  # 主线程放行 pipeline 继续执行
    render_count = [0]

    class GatedPipeline(Pipeline):
        """在 run() 入口等待，让主线程有机会 cancel。"""

        def run(self, job, store_ref, cancel):  # type: ignore[override]
            pipeline_enter.set()
            allow_pipeline.wait(timeout=5)
            super().run(job, store_ref, cancel)

    class CountingRenderer(FakeReportRenderer):
        def render(
            self, meta, transcript, frames, analysis, job_dir, analyzed_at, analyzed_by=None
        ):  # type: ignore[override]
            render_count[0] += 1
            return super().render(
                meta, transcript, frames, analysis, job_dir, analyzed_at, analyzed_by
            )

    gated = GatedPipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=CountingRenderer(),
    )
    manager = JobManager(
        settings=settings,
        store=store,
        pipeline=gated,
        link_parser=FakeLinkParser(),
    )
    manager.start()
    try:
        job = manager.submit(YT_URL)
        # 等 pipeline.run 被调用（worker 已领取任务，窗口打开）
        assert pipeline_enter.wait(timeout=5), "pipeline.run 未被调用"

        # 在 pipeline 被阻塞、尚未推进的窗口里 cancel
        # 修复前：此时 job 在 store 里可能仍是 queued（worker 还没写 running），
        # cancel 会把它改成 cancelled，但 pipeline 仍会跑（token 没触发）
        # 修复后：cancel 在同一把锁内触发 token，pipeline 感知取消
        manager.cancel(job.id)

        # 放行 pipeline
        allow_pipeline.set()
        assert manager.wait_idle(timeout=10)

        final = store.get(job.id)
        # 修复后：任务被取消，render 不应执行
        assert final.status == JobStatus.CANCELLED
        assert render_count[0] == 0
    finally:
        manager.stop()


# ── 新增：cancel → retry 只执行一次（issue 2）────────────────────────────
def test_cancel_retry_executes_exactly_once(settings: Settings, store: JobStore) -> None:
    """
    Issue 2：排队中取消后 retry，队列里会有两个相同 id，任务只应执行一次。
    用 renderer（每次 pipeline 必执行）计数来验证，meta.json 缓存不影响结果。
    """
    # 用 job_dir 名称来区分 j2 的 render 次数，避免把 j1 的 render 计入
    j2_render_count = [0]
    j2_id_holder: list[str] = []
    worker_busy = threading.Event()
    allow_first = threading.Event()

    class CountingRenderer(FakeReportRenderer):
        def render(
            self, meta, transcript, frames, analysis, job_dir, analyzed_at, analyzed_by=None
        ):  # type: ignore[override]
            # 只统计 j2 的 render 调用
            if j2_id_holder and job_dir.name == j2_id_holder[0]:
                j2_render_count[0] += 1
            return super().render(
                meta, transcript, frames, analysis, job_dir, analyzed_at, analyzed_by
            )

    class SlowOnce(FakeVideoSource):
        _first = True

        def resolve(self, link):  # type: ignore[override]
            if SlowOnce._first:
                SlowOnce._first = False
                worker_busy.set()
                allow_first.wait(timeout=5)
            return super().resolve(link)

    pipeline = Pipeline(
        settings=settings,
        source=SlowOnce(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=CountingRenderer(),
    )
    manager = JobManager(
        settings=settings,
        store=store,
        pipeline=pipeline,
        link_parser=FakeLinkParser(),
    )
    manager.start()
    try:
        # 先提交一个慢任务占住 worker
        manager.submit(YT_URL)
        worker_busy.wait(timeout=5)

        # 提交第二个（排队中）
        j2 = manager.submit("https://www.youtube.com/watch?v=xyz999")
        j2_id_holder.append(j2.id)
        assert store.get(j2.id).status == JobStatus.QUEUED

        # cancel 第二个（此时仍在队列中），原始队列条目仍在
        manager.cancel(j2.id)
        assert store.get(j2.id).status == JobStatus.CANCELLED

        # retry：再次入队 → 队列里现在有两个 j2.id 条目
        manager.retry(j2.id)

        # 放行第一个任务
        allow_first.set()
        assert manager.wait_idle(timeout=10)

        # j2 恰好执行了一次（若 j2 跑两次，render_count 为 2）
        assert store.get(j2.id).status == JobStatus.DONE
        assert j2_render_count[0] == 1
    finally:
        manager.stop()


# ── stop() 取消正在运行的任务（issue 5）──────────────────────────────────
def test_stop_cancels_running_task_as_interrupted(settings: Settings, store: JobStore) -> None:
    """stop() 应取消正在运行的任务，任务以 failed/INTERRUPTED 结束（可重试）"""
    running_event = threading.Event()

    class SlowSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[override]
            running_event.set()
            for _ in range(100):
                cancel.raise_if_cancelled()
                time.sleep(0.05)
            return super().download(meta, dest_dir, progress, cancel)

    manager = build_manager(settings, store, source=SlowSource())
    manager.start()
    job = manager.submit(YT_URL)
    assert running_event.wait(timeout=5), "任务未开始运行"

    manager.stop()

    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.INTERRUPTED


# ── 复审 N3：stop() 先置停止标记再取消，快速结束的任务也会改写为 INTERRUPTED ──
def test_stop_marks_interrupted_even_when_task_exits_immediately(
    settings: Settings, store: JobStore
) -> None:
    running_event = threading.Event()

    class FastExitSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[override]
            running_event.set()
            while not cancel.cancelled:
                time.sleep(0.001)
            cancel.raise_if_cancelled()
            return super().download(meta, dest_dir, progress, cancel)

    manager = build_manager(settings, store, source=FastExitSource())
    manager.start()
    job = manager.submit(YT_URL)
    assert running_event.wait(timeout=5)
    manager.stop()
    final = store.get(job.id)
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.INTERRUPTED


def test_user_cancel_is_not_rewritten_by_later_stop(settings: Settings, store: JobStore) -> None:
    running_event = threading.Event()

    class SlowSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[override]
            running_event.set()
            for _ in range(200):
                cancel.raise_if_cancelled()
                time.sleep(0.01)
            return super().download(meta, dest_dir, progress, cancel)

    manager = build_manager(settings, store, source=SlowSource())
    manager.start()
    job = manager.submit(YT_URL)
    assert running_event.wait(timeout=5)
    manager.cancel(job.id)
    manager.stop()
    assert store.get(job.id).status == JobStatus.CANCELLED
