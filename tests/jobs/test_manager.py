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
    job.__dict__["status"] = JobStatus.RUNNING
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
    job.__dict__["status"] = JobStatus.RUNNING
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
