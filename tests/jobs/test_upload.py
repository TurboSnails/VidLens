"""测试 JobManager.submit_upload、JobStore.create_upload、启动时暂存清理。

Spec 场景覆盖（local-upload spec.md）：
- 上传 mp4 成功：meta.json / media.json 预写，任务入队跑完（DONE）
- 失败后重试：复用已上传文件（media.json 中的路径仍存在）
- 完成后删除副本（keep_video=False）
- 完成后保留副本（keep_video=True）
- 启动时清理残留 .part 文件
"""

from __future__ import annotations

from pathlib import Path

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
    Platform,
    ProgressCallback,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
    VideoMeta,
)
from vidlens.sources.local import MediaProbe

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

_VIDEO_90 = MediaProbe(has_video=True, has_audio=True, duration_s=90.0)
_VIDEO_60 = MediaProbe(has_video=True, has_audio=True, duration_s=60.0)
_AUDIO_3000 = MediaProbe(has_video=False, has_audio=True, duration_s=3000.0)


def build_manager(
    settings: Settings,
    store: JobStore,
    analyzer: FakeAnalyzer | None = None,
    keep_video: bool = False,
    transcriber: FakeTranscriber | None = None,
    frames: FakeFrameExtractor | None = None,
) -> JobManager:
    s = Settings(
        data_dir=settings.data_dir,
        keep_video=keep_video,
    )
    pipeline = Pipeline(
        settings=s,
        source=FakeVideoSource(),
        transcriber=transcriber or FakeTranscriber(),
        frames=frames or FakeFrameExtractor(),
        analyzer=analyzer or FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    return JobManager(
        settings=s,
        store=store,
        pipeline=pipeline,
        link_parser=FakeLinkParser(),
    )


# ── JobStore.create_upload ─────────────────────────────────────────────────


def test_store_create_upload(tmp_path: Path) -> None:
    jobs_dir = tmp_path / "jobs"
    jobs_dir.mkdir()
    store = JobStore(jobs_dir)

    job = store.create_upload("产品演示.mp4")
    assert job.platform == Platform.LOCAL
    assert job.url == "local:产品演示.mp4"
    assert job.input == "产品演示.mp4"
    assert job.status == JobStatus.QUEUED

    # job.json 存在
    assert (jobs_dir / job.id / "job.json").exists()


# ── submit_upload: 预写 meta.json / media.json ──────────────────────────────


def test_submit_upload_prewrite_meta_and_media(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store)

    # 准备暂存文件
    staged = settings.uploads_dir / "abc.part"
    staged.write_bytes(b"fake video data")

    job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)

    job_dir = settings.jobs_dir / job.id

    # meta.json 已写入
    meta = VideoMeta.model_validate_json((job_dir / "meta.json").read_text())
    assert meta.platform == Platform.LOCAL
    assert meta.title == "产品演示"
    assert meta.duration_s == 90.0
    assert meta.url == "local:产品演示.mp4"

    # media.json 已写入
    from vidlens.models import DownloadedMedia

    media = DownloadedMedia.model_validate_json((job_dir / "media.json").read_text())
    assert media.video_path.exists()
    assert media.video_path.suffix == ".mp4"

    # 暂存文件已移走（不再存在于 uploads_dir）
    assert not staged.exists()

    # 文件在 upload/ 子目录中
    assert (job_dir / "upload" / "source.mp4").exists()


def test_submit_upload_job_meta_set(tmp_path: Path) -> None:
    """job.meta 在 submit_upload 后立即设置（列表显示标题）"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store)

    staged = settings.uploads_dir / "abc.part"
    staged.write_bytes(b"fake video data")

    job = manager.submit_upload("测试视频.mp4", staged, _VIDEO_60)
    assert job.meta is not None
    assert job.meta.title == "测试视频"


# ── submit_upload → 流水线运行到 DONE ──────────────────────────────────────


def test_submit_upload_runs_to_done(tmp_path: Path) -> None:
    """Scenario: 上传 mp4 成功 — 任务状态最终为 DONE"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store)
    manager.start()

    try:
        staged = settings.uploads_dir / "abc.part"
        staged.write_bytes(b"fake video data")

        job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
        assert final.status == JobStatus.DONE
    finally:
        manager.stop()


def test_submit_upload_delete_on_done(tmp_path: Path) -> None:
    """Scenario: 完成后删除副本（keep_video=False）"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store, keep_video=False)
    manager.start()

    try:
        staged = settings.uploads_dir / "abc.part"
        staged.write_bytes(b"fake video data")

        job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
        assert final.status == JobStatus.DONE

        # 视频文件已删除
        job_dir = settings.jobs_dir / job.id
        assert not (job_dir / "upload" / "source.mp4").exists()
    finally:
        manager.stop()


def test_submit_upload_keep_video_on_done(tmp_path: Path) -> None:
    """keep_video=True → 完成后保留视频文件"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store, keep_video=True)
    manager.start()

    try:
        staged = settings.uploads_dir / "abc.part"
        staged.write_bytes(b"fake video data")

        job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
        assert final.status == JobStatus.DONE

        job_dir = settings.jobs_dir / job.id
        assert (job_dir / "upload" / "source.mp4").exists()
    finally:
        manager.stop()


def test_submit_upload_file_kept_on_failure(tmp_path: Path) -> None:
    """Scenario: 失败任务保留上传文件（以便重试）"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    fail_analyzer = FakeAnalyzer(
        raise_error=VidLensError(ErrorCode.LLM_NOT_CONFIGURED, "未配置凭据")
    )
    manager = build_manager(settings, store, analyzer=fail_analyzer)
    manager.start()

    try:
        staged = settings.uploads_dir / "abc.part"
        staged.write_bytes(b"fake video data")

        job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
        assert final.status == JobStatus.FAILED

        job_dir = settings.jobs_dir / job.id
        assert (job_dir / "upload" / "source.mp4").exists()
    finally:
        manager.stop()


def test_submit_upload_retry_reuses_file(tmp_path: Path) -> None:
    """Scenario: 失败后重试 — 复用已上传文件"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)

    # 第一次：分析失败
    fail_analyzer = FakeAnalyzer(
        raise_error=VidLensError(ErrorCode.LLM_NOT_CONFIGURED, "未配置凭据")
    )
    manager = build_manager(settings, store, analyzer=fail_analyzer)
    manager.start()

    staged = settings.uploads_dir / "abc.part"
    staged.write_bytes(b"fake video data")

    job = manager.submit_upload("产品演示.mp4", staged, _VIDEO_90)
    assert manager.wait_idle(timeout=10)
    assert manager.get(job.id).status == JobStatus.FAILED
    manager.stop()

    # 重新构建 manager（模拟服务重启），使用会成功的 analyzer
    store2 = JobStore(settings.jobs_dir)
    pipeline = Pipeline(
        settings=settings,
        source=FakeVideoSource(),
        transcriber=FakeTranscriber(),
        frames=FakeFrameExtractor(),
        analyzer=FakeAnalyzer(),
        renderer=FakeReportRenderer(),
    )
    from vidlens.jobs.manager import JobManager

    manager2 = JobManager(
        settings=settings,
        store=store2,
        pipeline=pipeline,
        link_parser=FakeLinkParser(),
    )
    manager2.start()
    try:
        retried = manager2.retry(job.id)
        assert manager2.wait_idle(timeout=10)
        final = manager2.get(retried.id)
        assert final.status == JobStatus.DONE
    finally:
        manager2.stop()


# ── 启动时清理残留 .part ────────────────────────────────────────────────────


def test_manager_start_cleans_stale_parts(tmp_path: Path) -> None:
    """Scenario: 服务启动时清理残留的 .part 暂存文件"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)

    # 预先放一个残留 .part 文件
    stale = settings.uploads_dir / "stale_upload.part"
    stale.write_bytes(b"partial data")
    assert stale.exists()

    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store)
    manager.start()
    try:
        pass
    finally:
        manager.stop()

    assert not stale.exists()


def test_submit_upload_move_failure_leaves_no_orphan_job(tmp_path: Path) -> None:
    """移动暂存文件失败（如跨盘/权限）时，不留下孤儿任务，异常向上抛出。"""
    from unittest.mock import patch

    import pytest

    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    store = JobStore(settings.jobs_dir)
    manager = build_manager(settings, store)
    staged = settings.uploads_dir / "abc.part"
    staged.write_bytes(b"fake video data")

    with (
        patch("vidlens.jobs.manager.shutil.move", side_effect=OSError(18, "cross-device")),
        pytest.raises(OSError),
    ):
        manager.submit_upload(
            "a.mp4", staged, MediaProbe(has_video=True, has_audio=True, duration_s=10.0)
        )

    assert store.list() == []
    assert list(settings.jobs_dir.iterdir()) == []


# ── add-audio-upload：音频任务 ────────────────────────────────────────────


class _SpeechTranscriber(FakeTranscriber):
    def transcribe(
        self, media: DownloadedMedia, progress: ProgressCallback, cancel: CancelToken
    ) -> Transcript:
        progress(1.0, "转写完成")
        return Transcript(
            source=TranscriptSource.ASR,
            language="zh",
            segments=[TranscriptSegment(start=0.0, end=3.0, text="大家好，欢迎收听")],
        )


class _SilentTranscriber(FakeTranscriber):
    def transcribe(
        self, media: DownloadedMedia, progress: ProgressCallback, cancel: CancelToken
    ) -> Transcript:
        progress(1.0, "转写完成")
        return Transcript(source=TranscriptSource.ASR, language=None, segments=[])


class _CountingFrames(FakeFrameExtractor):
    def __init__(self) -> None:
        self.calls = 0

    def extract(
        self,
        video_path: Path,
        frames_dir: Path,
        duration_s: float | None,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> list[Frame]:
        self.calls += 1
        raise VidLensError(ErrorCode.FRAMES_FAILED, "所有帧截图均失败，无法提取关键帧")


class _CountingAnalyzer(FakeAnalyzer):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.frames_seen: list[list[Frame]] = []

    def analyze(self, meta, transcript, frames, job_dir, *, cancel=None):  # type: ignore[no-untyped-def]
        self.calls += 1
        self.frames_seen.append(frames)
        return super().analyze(meta, transcript, frames, job_dir)


def _audio_setup(tmp_path: Path) -> tuple[Settings, JobStore, Path]:
    """返回 (settings, store, staged)；staged 由 _stage() 在 manager.start() 之后写入
    （start 会清理残留的 .part 暂存文件）。"""
    settings = Settings(data_dir=tmp_path)
    settings.jobs_dir.mkdir(parents=True)
    settings.uploads_dir.mkdir(parents=True)
    return settings, JobStore(settings.jobs_dir), settings.uploads_dir / "abc.part"


def _stage(staged: Path) -> Path:
    staged.write_bytes(b"fake media data")
    return staged


def test_submit_upload_audio_marks_audio_only(tmp_path: Path) -> None:
    """Scenario: 上传 mp3 成功 → meta.json 标记纯音频，文件保留 .mp3 扩展名"""
    settings, store, staged = _audio_setup(tmp_path)
    manager = build_manager(settings, store)
    job = manager.submit_upload("播客第 12 期.mp3", _stage(staged), _AUDIO_3000)
    job_dir = settings.jobs_dir / job.id
    meta = VideoMeta.model_validate_json((job_dir / "meta.json").read_text())
    assert meta.audio_only is True
    assert meta.title == "播客第 12 期"
    assert meta.duration_s == 3000.0
    assert (job_dir / "upload" / "source.mp3").exists()
    assert job.meta is not None and job.meta.audio_only is True


def test_audio_job_skips_frames_and_runs_to_done(tmp_path: Path) -> None:
    """Scenario: 音频任务的截图阶段 → 不调用截图器，截图为空，任务完成"""
    settings, store, staged = _audio_setup(tmp_path)
    frames = _CountingFrames()
    analyzer = _CountingAnalyzer()
    manager = build_manager(
        settings, store, analyzer=analyzer, transcriber=_SpeechTranscriber(), frames=frames
    )
    manager.start()
    try:
        job = manager.submit_upload("播客.mp3", _stage(staged), _AUDIO_3000)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
    finally:
        manager.stop()
    assert final.status == JobStatus.DONE, final.error
    assert frames.calls == 0
    assert analyzer.calls == 1 and analyzer.frames_seen == [[]]
    job_dir = settings.jobs_dir / job.id
    assert (job_dir / "frames.json").read_text(encoding="utf-8").strip() == "[]"
    timing = final.stage_timings[JobStage.EXTRACTING_FRAMES]
    assert timing.started_at is not None and timing.finished_at is not None


def test_audio_job_without_speech_fails_before_analysis(tmp_path: Path) -> None:
    """Scenario: 音频里没有语音 → TRANSCRIBE_FAILED，不调用模型"""
    settings, store, staged = _audio_setup(tmp_path)
    analyzer = _CountingAnalyzer()
    manager = build_manager(settings, store, analyzer=analyzer, transcriber=_SilentTranscriber())
    manager.start()
    try:
        job = manager.submit_upload("纯音乐.mp3", _stage(staged), _AUDIO_3000)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
    finally:
        manager.stop()
    assert final.status == JobStatus.FAILED
    assert final.error is not None
    assert final.error.code == ErrorCode.TRANSCRIBE_FAILED
    assert final.error.message == "音频里没有识别到语音，无法分析"
    assert analyzer.calls == 0


def test_video_job_without_speech_still_analyzed(tmp_path: Path) -> None:
    """回归：视频任务没有语音时仍按画面分析（行为不变）"""
    settings, store, staged = _audio_setup(tmp_path)
    analyzer = _CountingAnalyzer()
    manager = build_manager(settings, store, analyzer=analyzer, transcriber=_SilentTranscriber())
    manager.start()
    try:
        job = manager.submit_upload("无声演示.mp4", _stage(staged), _VIDEO_60)
        assert manager.wait_idle(timeout=10)
        final = manager.get(job.id)
    finally:
        manager.stop()
    assert final.status == JobStatus.DONE
    assert analyzer.calls == 1
