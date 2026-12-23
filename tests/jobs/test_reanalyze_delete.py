"""重新分析、删除、版本列表：任务层行为与并发。"""

import errno
import json
import os
import shutil
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.jobs.manager import JobManager
from vidlens.jobs.pipeline import Pipeline
from vidlens.jobs.store import JobStore
from vidlens.models import Frame, Job, JobStatus, LlmProvider, TranscriptSource
from vidlens.sources.local import MediaProbe

from .conftest import (
    FakeAnalyzer,
    FakeFrameExtractor,
    FakeLinkParser,
    FakeReportRenderer,
    FakeTranscriber,
    FakeVideoSource,
)

YT_URL = "https://www.youtube.com/watch?v=abc123"


class CountingSource(FakeVideoSource):
    def __init__(self) -> None:
        super().__init__()
        self.downloads = 0

    def download(self, meta, dest_dir, progress, cancel):  # type: ignore[no-untyped-def]
        self.downloads += 1
        return super().download(meta, dest_dir, progress, cancel)


class CountingTranscriber(FakeTranscriber):
    calls = 0

    def transcribe(self, media, progress, cancel):  # type: ignore[no-untyped-def]
        self.calls += 1
        return super().transcribe(media, progress, cancel)


class FileFrameExtractor(FakeFrameExtractor):
    """写出真实的截图文件。"""

    calls = 0

    def extract(self, video_path, frames_dir, duration_s, progress, cancel):  # type: ignore[no-untyped-def]
        self.calls += 1
        (frames_dir / "F01.jpg").write_bytes(b"jpg-1")
        (frames_dir / "F02.jpg").write_bytes(b"jpg-2")
        return [
            Frame(id="F01", t=1.0, path="frames/F01.jpg"),
            Frame(id="F02", t=2.0, path="frames/F02.jpg"),
        ]


class Env:
    def __init__(self, settings: Settings, store: JobStore, **kwargs: object) -> None:
        self.source = CountingSource()
        self.transcriber = CountingTranscriber()
        self.frames = FileFrameExtractor()
        cls = kwargs.get("pipeline_cls", Pipeline)
        self.pipeline = cls(  # type: ignore[operator]
            settings=settings,
            source=kwargs.get("source", self.source),
            transcriber=self.transcriber,
            frames=self.frames,
            analyzer=kwargs.get("analyzer", FakeAnalyzer()),
            renderer=FakeReportRenderer(),
        )
        self.manager = JobManager(settings, store, self.pipeline, FakeLinkParser())


@pytest.fixture
def env(settings: Settings, store: JobStore):  # type: ignore[no-untyped-def]
    e = Env(settings, store)
    e.manager.start()
    yield e
    e.manager.stop()


def done_job(env: Env, provider: LlmProvider | None = None) -> Job:
    job = env.manager.submit(YT_URL, provider)
    assert env.manager.wait_idle(timeout=10)
    final = env.manager.get(job.id)
    assert final.status == JobStatus.DONE
    return final


def dir_names(settings: Settings) -> set[str]:
    return {p.name for p in settings.jobs_dir.iterdir()}


def wait_until(cond: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 5
    while not cond():
        assert time.monotonic() < deadline
        time.sleep(0.01)


# ── 重新分析 ──────────────────────────────────────────────────────────


def test_reanalyze_reuses_transcript_and_frames(
    env: Env, settings: Settings, store: JobStore
) -> None:
    old = done_job(env, LlmProvider.CODEX)
    old_dir = store.job_dir(old.id)
    old_report = (old_dir / "report" / "report.md").read_text(encoding="utf-8")
    assert not (old_dir / "video.mp4").exists()  # 原视频已清理

    new = env.manager.reanalyze(old.id, LlmProvider.CLAUDE)
    assert new.id != old.id
    assert new.status == JobStatus.QUEUED
    assert new.llm_provider == LlmProvider.CLAUDE
    assert new.source_job_id == old.id
    assert new.meta == old.meta
    assert env.manager.wait_idle(timeout=10)

    assert env.manager.get(new.id).status == JobStatus.DONE
    assert (env.source.downloads, env.transcriber.calls, env.frames.calls) == (1, 1, 1)
    new_dir = store.job_dir(new.id)
    assert (new_dir / "frames" / "F02.jpg").read_bytes() == b"jpg-2"
    assert "Claude" in (new_dir / "report" / "report.md").read_text(encoding="utf-8")
    assert env.manager.get(old.id) == old
    assert (old_dir / "report" / "report.md").read_text(encoding="utf-8") == old_report


def test_reanalyze_without_provider_inherits(env: Env) -> None:
    old = done_job(env, LlmProvider.GEMINI)
    assert env.manager.reanalyze(old.id).llm_provider == LlmProvider.GEMINI


def test_reanalyze_chain_keeps_first_source_and_versions(env: Env) -> None:
    first = done_job(env)
    done_job(env)  # 无关任务
    second = env.manager.reanalyze(first.id)
    assert env.manager.wait_idle(timeout=10)
    third = env.manager.reanalyze(second.id)
    assert env.manager.wait_idle(timeout=10)

    assert third.source_job_id == first.id
    assert [j.id for j in env.manager.versions(second.id)] == [third.id, second.id, first.id]

    env.manager.delete(first.id)
    assert [j.id for j in env.manager.versions(third.id)] == [third.id, second.id]


def test_reanalyze_failure_then_retry_needs_no_download(
    settings: Settings, store: JobStore
) -> None:
    ok = Env(settings, store)
    ok.manager.start()
    old = done_job(ok)
    ok.manager.stop()

    bad = Env(settings, store, analyzer=FakeAnalyzer(VidLensError(ErrorCode.LLM_ERROR, "x")))
    bad.manager.start()
    new = bad.manager.reanalyze(old.id)
    assert bad.manager.wait_idle(timeout=10)
    bad.manager.stop()
    assert store.get(new.id).status == JobStatus.FAILED

    again = Env(settings, store)
    again.manager.start()
    try:
        again.manager.retry(new.id)
        assert again.manager.wait_idle(timeout=10)
        assert store.get(new.id).status == JobStatus.DONE
        assert (again.source.downloads, again.transcriber.calls, again.frames.calls) == (0, 0, 0)
        assert store.get(old.id).status == JobStatus.DONE
    finally:
        again.manager.stop()


def test_reanalyze_audio_only(env: Env, store: JobStore) -> None:
    old = done_job(env)
    job_dir = store.job_dir(old.id)
    meta = json.loads((job_dir / "meta.json").read_text())
    meta["audio_only"] = True
    (job_dir / "meta.json").write_text(json.dumps(meta))
    (job_dir / "transcript.json").write_text(
        json.dumps(
            {"source": TranscriptSource.ASR, "segments": [{"start": 0, "end": 1, "text": "你好"}]}
        )
    )
    shutil.rmtree(job_dir / "frames")
    (job_dir / "frames.json").write_text("[]")

    new = env.manager.reanalyze(old.id)
    assert env.manager.wait_idle(timeout=10)
    assert env.manager.get(new.id).status == JobStatus.DONE
    assert env.source.downloads == 1


@pytest.mark.parametrize(
    "status", [JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.FAILED, JobStatus.CANCELLED]
)
def test_reanalyze_requires_done(env: Env, store: JobStore, status: JobStatus) -> None:
    job = done_job(env)
    job.status = status
    store.save(job)
    with pytest.raises(VidLensError) as err:
        env.manager.reanalyze(job.id)
    assert err.value.code == ErrorCode.INVALID_STATE


def _set_frame_path(job_dir: Path, path: str) -> None:
    (job_dir / "frames.json").write_text(json.dumps([{"id": "F01", "t": 1, "path": path}]))


def _damage_outside_file(job_dir: Path, path: str) -> None:
    (job_dir.parent.parent / "secret.jpg").write_bytes(b"secret")
    _set_frame_path(job_dir, path)


def _symlink_frame(job_dir: Path) -> None:
    (job_dir.parent.parent / "secret.jpg").write_bytes(b"secret")
    (job_dir / "frames" / "F01.jpg").unlink()
    os.symlink(job_dir.parent.parent / "secret.jpg", job_dir / "frames" / "F01.jpg")


def _symlink_frames_dir(job_dir: Path) -> None:
    outside = job_dir.parent.parent / "outside"
    (job_dir / "frames").rename(outside)
    os.symlink(outside, job_dir / "frames")


DAMAGES: dict[str, Callable[[Path], None]] = {
    "missing_frame": lambda d: (d / "frames" / "F02.jpg").unlink(),
    "no_transcript": lambda d: (d / "transcript.json").unlink(),
    "bad_transcript": lambda d: (d / "transcript.json").write_text("{"),
    "no_meta": lambda d: (d / "meta.json").unlink(),
    "bad_meta": lambda d: (d / "meta.json").write_text("[]"),
    "no_frames_json": lambda d: (d / "frames.json").unlink(),
    "bad_frames_json": lambda d: (d / "frames.json").write_text('{"a": 1}'),
    "traversal": lambda d: _damage_outside_file(d, "frames/../../../secret.jpg"),
    "absolute": lambda d: _damage_outside_file(d, str(d.parent.parent / "secret.jpg")),
    "not_under_frames": lambda d: _set_frame_path(d, "job.json"),
    "nul_byte": lambda d: _set_frame_path(d, "frames/\x00.jpg"),
    "symlink_file": _symlink_frame,
    "symlink_dir": _symlink_frames_dir,
}


@pytest.mark.parametrize("damage", DAMAGES)
def test_reanalyze_rejects_incomplete_or_unsafe_source(
    env: Env, settings: Settings, store: JobStore, damage: str
) -> None:
    old = done_job(env)
    DAMAGES[damage](store.job_dir(old.id))
    before = dir_names(settings)

    with pytest.raises(VidLensError) as err:
        env.manager.reanalyze(old.id)

    assert err.value.code == ErrorCode.INVALID_STATE
    assert any("\u4e00" <= c <= "\u9fff" for c in err.value.message)
    assert dir_names(settings) == before
    assert env.manager.wait_idle(timeout=1)


@pytest.mark.parametrize(
    "errno_,code",
    [
        (errno.ENOSPC, ErrorCode.INSUFFICIENT_STORAGE),
        (errno.EDQUOT, ErrorCode.INSUFFICIENT_STORAGE),
        (errno.EIO, ErrorCode.INTERNAL),
    ],
)
def test_reanalyze_copy_failure_leaves_nothing(
    env: Env, settings: Settings, monkeypatch: pytest.MonkeyPatch, errno_: int, code: ErrorCode
) -> None:
    old = done_job(env)
    before = dir_names(settings)

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError(errno_, "boom")

    monkeypatch.setattr(shutil, "copyfile", boom)
    with pytest.raises(VidLensError) as err:
        env.manager.reanalyze(old.id)
    assert err.value.code == code
    assert dir_names(settings) == before


def test_reanalyze_writes_job_json_last(
    env: Env, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = done_job(env)
    real_write = store._write
    seen: list[set[str]] = []

    def spy(job: Job) -> None:
        if job.id != old.id and not seen:
            seen.append({p.name for p in store.job_dir(job.id).rglob("*")})
        real_write(job)

    monkeypatch.setattr(store, "_write", spy)
    env.manager.reanalyze(old.id)
    assert seen[0] == {
        "meta.json",
        "transcript.json",
        "frames.json",
        "frames",
        "F01.jpg",
        "F02.jpg",
    }
    assert env.manager.wait_idle(timeout=10)


# ── 跳过下载 ──────────────────────────────────────────────────────────


def test_kept_video_is_still_cleaned_when_cache_complete(env: Env, store: JobStore) -> None:
    """转写与截图齐全且视频还在：完成后仍要删除原视频。"""
    old = done_job(env)
    job_dir = store.job_dir(old.id)
    (job_dir / "video.mp4").write_bytes(b"v")
    (job_dir / "media.json").write_text(json.dumps({"video_path": str(job_dir / "video.mp4")}))
    old.status = JobStatus.FAILED
    store.save(old)

    env.manager.retry(old.id)
    assert env.manager.wait_idle(timeout=10)

    assert env.manager.get(old.id).status == JobStatus.DONE
    assert env.source.downloads == 1
    assert not (job_dir / "video.mp4").exists()
    assert not (job_dir / "media.json").exists()


@pytest.mark.parametrize("missing", ["transcript.json", "frames.json", "frames/F01.jpg"])
def test_incomplete_cache_downloads_again(env: Env, store: JobStore, missing: str) -> None:
    old = done_job(env)
    (store.job_dir(old.id) / missing).unlink()
    old.status = JobStatus.FAILED
    store.save(old)

    env.manager.retry(old.id)
    assert env.manager.wait_idle(timeout=10)
    assert env.manager.get(old.id).status == JobStatus.DONE
    assert env.source.downloads == 2


# ── 删除 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("status", [JobStatus.DONE, JobStatus.FAILED, JobStatus.CANCELLED])
def test_delete_finished_job(
    env: Env, settings: Settings, store: JobStore, status: JobStatus
) -> None:
    job = done_job(env)
    keep = done_job(env)
    job.status = status
    store.save(job)

    env.manager.delete(job.id)

    assert dir_names(settings) == {keep.id}
    with pytest.raises(VidLensError) as err:
        env.manager.get(job.id)
    assert err.value.code == ErrorCode.NOT_FOUND
    with pytest.raises(VidLensError):
        env.manager.delete(job.id)


def test_delete_removes_files_without_holding_job_lock(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    """递归删除可能很慢，期间不能占着任务锁。"""
    job = done_job(env)
    real_rmtree = shutil.rmtree
    calls: list[tuple[str, bool]] = []

    def spy(path: Path, *args: object, **kwargs: object) -> None:
        calls.append((path.name, env.manager._lock.locked()))
        real_rmtree(path)

    monkeypatch.setattr(shutil, "rmtree", spy)
    env.manager.delete(job.id)
    assert calls == [(f".trash-{job.id}", False)]


@pytest.mark.parametrize("status", [JobStatus.QUEUED, JobStatus.RUNNING])
def test_delete_unfinished_job_rejected(env: Env, store: JobStore, status: JobStatus) -> None:
    job = done_job(env)
    job.status = status
    store.save(job)
    with pytest.raises(VidLensError) as err:
        env.manager.delete(job.id)
    assert err.value.code == ErrorCode.INVALID_STATE
    assert "取消" in err.value.message
    assert store.job_dir(job.id).is_dir()


@pytest.mark.parametrize("job_id", ["..", "../../x", "", ".trash-20260101-000000-aaaaaa"])
def test_delete_illegal_id(env: Env, settings: Settings, job_id: str) -> None:
    done_job(env)
    before = sorted(settings.data_dir.rglob("*"))
    with pytest.raises(VidLensError) as err:
        env.manager.delete(job_id)
    assert err.value.code == ErrorCode.NOT_FOUND
    assert sorted(settings.data_dir.rglob("*")) == before


def test_delete_does_not_follow_symlinks(env: Env, settings: Settings, store: JobStore) -> None:
    job = done_job(env)
    outside = settings.data_dir / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("k")
    os.symlink(outside, store.job_dir(job.id) / "link")
    env.manager.delete(job.id)
    assert (outside / "keep.txt").read_text() == "k"


def test_interrupted_delete_is_hidden_and_cleaned_on_start(
    env: Env, settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    job = done_job(env)

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("interrupted")

    with monkeypatch.context() as m:
        m.setattr(shutil, "rmtree", fail)
        env.manager.delete(job.id)  # 删除失败只记警告

    assert dir_names(settings) == {f".trash-{job.id}"}
    assert env.manager.list() == []

    restarted = Env(settings, store)
    restarted.manager.start()
    try:
        assert dir_names(settings) == set()
    finally:
        restarted.manager.stop()


def test_list_ignores_non_id_directories(env: Env, settings: Settings, store: JobStore) -> None:
    job = done_job(env)
    shutil.copytree(store.job_dir(job.id), settings.jobs_dir / f".trash-{job.id}")
    assert [j.id for j in store.list()] == [job.id]


def test_list_page_returns_total(env: Env) -> None:
    ids = [done_job(env).id for _ in range(3)]
    jobs, total = env.manager.list_page(2)
    assert [j.id for j in jobs] == [ids[2], ids[1]]
    assert total == 3


# ── 并发 ──────────────────────────────────────────────────────────────


class Race:
    """在后台线程执行操作，记录结果或异常。"""

    def __init__(self, fn: Callable[[], object]) -> None:
        self.error: BaseException | None = None
        self.result: object = None

        def run() -> None:
            try:
                self.result = fn()
            except BaseException as exc:
                self.error = exc

        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()

    def join(self) -> None:
        self.thread.join(timeout=5)
        assert not self.thread.is_alive()


def test_delete_during_retry_does_not_resurrect(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(settings, store)  # 不启动工作线程：重试后任务保持 queued
    job = store.create(YT_URL, FakeLinkParser()(YT_URL))
    job.status = JobStatus.FAILED
    store.save(job)

    entered, release = threading.Event(), threading.Event()
    real_save = store.save

    def slow_save(j: Job) -> None:
        entered.set()
        release.wait(timeout=5)
        real_save(j)

    monkeypatch.setattr(store, "save", slow_save)
    retry = Race(lambda: env.manager.retry(job.id))
    assert entered.wait(timeout=5)
    delete = Race(lambda: env.manager.delete(job.id))
    time.sleep(0.2)
    assert delete.thread.is_alive()  # 删除在等重试完成
    release.set()
    retry.join()
    delete.join()

    assert retry.error is None
    assert isinstance(delete.error, VidLensError)
    assert delete.error.code == ErrorCode.INVALID_STATE
    assert store.get(job.id).status == JobStatus.QUEUED


def test_delete_then_retry_is_not_found(env: Env, settings: Settings) -> None:
    job = done_job(env)
    env.manager.delete(job.id)
    with pytest.raises(VidLensError) as err:
        env.manager.retry(job.id)
    assert err.value.code == ErrorCode.NOT_FOUND
    assert dir_names(settings) == set()


def test_delete_during_reanalyze_waits_for_copy(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    old = done_job(env)
    entered, release = threading.Event(), threading.Event()
    real_copy = shutil.copyfile

    def slow_copy(src: Path, dst: Path) -> object:
        entered.set()
        release.wait(timeout=5)
        return real_copy(src, dst)

    monkeypatch.setattr(shutil, "copyfile", slow_copy)
    reanalyze = Race(lambda: env.manager.reanalyze(old.id))
    assert entered.wait(timeout=5)
    delete = Race(lambda: env.manager.delete(old.id))
    time.sleep(0.2)
    assert delete.thread.is_alive()
    release.set()
    reanalyze.join()
    delete.join()

    assert reanalyze.error is None
    assert delete.error is None
    assert env.manager.wait_idle(timeout=10)
    new = reanalyze.result
    assert isinstance(new, Job)
    assert env.manager.get(new.id).status == JobStatus.DONE


def test_worker_skips_deleted_queued_job(settings: Settings, store: JobStore) -> None:
    started, release = threading.Event(), threading.Event()

    class SlowFirst(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[no-untyped-def]
            started.set()
            release.wait(timeout=5)
            return super().download(meta, dest_dir, progress, cancel)

    env = Env(settings, store, source=SlowFirst())
    env.manager.start()
    try:
        first = env.manager.submit(YT_URL)
        assert started.wait(timeout=5)
        second = env.manager.submit(YT_URL)
        third = env.manager.submit(YT_URL)
        env.manager.cancel(second.id)
        env.manager.delete(second.id)
        release.set()
        assert env.manager.wait_idle(timeout=10)
        assert store.get(first.id).status == JobStatus.DONE
        assert store.get(third.id).status == JobStatus.DONE
        assert dir_names(settings) == {first.id, third.id}
    finally:
        env.manager.stop()


def test_delete_rejected_while_cancelled_job_is_winding_down(
    settings: Settings, store: JobStore
) -> None:
    saved, release = threading.Event(), threading.Event()

    class LingeringPipeline(Pipeline):
        def run(self, job, store, cancel):  # type: ignore[no-untyped-def]
            super().run(job, store, cancel)
            saved.set()
            release.wait(timeout=5)

    class CancellableSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[no-untyped-def]
            wait_until(lambda: cancel.cancelled)
            cancel.raise_if_cancelled()
            return super().download(meta, dest_dir, progress, cancel)

    env = Env(settings, store, pipeline_cls=LingeringPipeline, source=CancellableSource())
    env.manager.start()
    try:
        job = env.manager.submit(YT_URL)
        wait_until(lambda: store.get(job.id).status == JobStatus.RUNNING)
        env.manager.cancel(job.id)
        assert saved.wait(timeout=5)
        assert store.get(job.id).status == JobStatus.CANCELLED

        with pytest.raises(VidLensError) as err:
            env.manager.delete(job.id)
        assert err.value.code == ErrorCode.INVALID_STATE

        release.set()
        assert env.manager.wait_idle(timeout=10)
        env.manager.delete(job.id)
        assert dir_names(settings) == set()
    finally:
        release.set()
        env.manager.stop()


# ── media.json 绝对路径失效（数据目录搬过位置）────────────────────────


def _moved_job(env: Env, store: JobStore, relative: str, recorded: str) -> tuple[Job, Path]:
    """缓存齐全的 failed 任务，media.json 指向已不存在的旧位置。"""
    old = done_job(env)
    job_dir = store.job_dir(old.id)
    video = job_dir / relative
    video.parent.mkdir(exist_ok=True)
    video.write_bytes(b"v")
    (job_dir / "media.json").write_text(json.dumps({"video_path": recorded}))
    old.status = JobStatus.FAILED
    store.save(old)
    return old, video


def _retry_to_done(env: Env, job_id: str) -> None:
    env.manager.retry(job_id)
    assert env.manager.wait_idle(timeout=10)
    assert env.manager.get(job_id).status == JobStatus.DONE


@pytest.mark.parametrize("relative", ["upload/source.mp4", "video.mp4"])
def test_moved_video_is_relocated_and_cleaned(env: Env, store: JobStore, relative: str) -> None:
    job, video = _moved_job(env, store, relative, f"/old/data/jobs/x/{relative}")
    _retry_to_done(env, job.id)
    assert env.source.downloads == 1  # 只有最初那一次
    assert not video.exists()
    assert not (video.parent / "media.json").exists()
    assert not (store.job_dir(job.id) / "media.json").exists()


def test_moved_video_is_used_and_media_json_updated(settings: Settings, store: JobStore) -> None:
    """转写缺失时直接用重新定位到的视频，不下载；KEEP_VIDEO 下 media.json 指向新位置。"""
    env = Env(settings.model_copy(update={"keep_video": True}), store)
    env.manager.start()
    try:
        job, video = _moved_job(env, store, "upload/source.mp4", "/old/upload/source.mp4")
        (store.job_dir(job.id) / "transcript.json").unlink()
        _retry_to_done(env, job.id)
        assert env.source.downloads == 1
        assert env.transcriber.calls == 2
        data = json.loads((store.job_dir(job.id) / "media.json").read_text())
        assert Path(data["video_path"]) == video.resolve()
        assert video.exists()
    finally:
        env.manager.stop()


@pytest.mark.parametrize("name", ["job.json", "gone.mp4", "..", "link.mp4"])
def test_untrusted_media_name_is_not_relocated(
    env: Env, settings: Settings, store: JobStore, name: str
) -> None:
    job, _ = _moved_job(env, store, "video.mp4", f"/old/{name}")
    job_dir = store.job_dir(job.id)
    outside = settings.data_dir / "outside.mp4"
    outside.write_bytes(b"o")
    os.symlink(outside, job_dir / "link.mp4")

    _retry_to_done(env, job.id)

    assert outside.read_bytes() == b"o"
    assert (job_dir / "job.json").exists()
    assert (job_dir / "video.mp4").exists()
    assert not (job_dir / "media.json").exists()  # 失效记录不留下


def test_relocation_rejects_upload_dir_linked_outside(
    env: Env, settings: Settings, store: JobStore
) -> None:
    """upload/ 本身是指向任务目录外的链接：里面的普通文件也不能当作本任务的视频。"""
    old = done_job(env)
    job_dir = store.job_dir(old.id)
    outside = settings.data_dir / "outside"
    outside.mkdir()
    (outside / "source.mp4").write_bytes(b"o")
    os.symlink(outside, job_dir / "upload")
    (job_dir / "media.json").write_text(json.dumps({"video_path": "/old/upload/source.mp4"}))
    old.status = JobStatus.FAILED
    store.save(old)

    _retry_to_done(env, old.id)

    assert (outside / "source.mp4").read_bytes() == b"o"


def test_relocation_rejects_link_to_another_job_file(env: Env, store: JobStore) -> None:
    """链接指向任务目录内的其他文件：当作视频会在完成后把它删掉。"""
    old = done_job(env)
    job_dir = store.job_dir(old.id)
    os.symlink(job_dir / "frames" / "F01.jpg", job_dir / "video.mp4")
    (job_dir / "media.json").write_text(json.dumps({"video_path": "/old/video.mp4"}))
    old.status = JobStatus.FAILED
    store.save(old)

    _retry_to_done(env, old.id)

    assert (job_dir / "frames" / "F01.jpg").read_bytes() == b"jpg-1"


def test_moved_subtitles_are_relocated(settings: Settings, store: JobStore) -> None:
    env = Env(settings.model_copy(update={"keep_video": True}), store)
    env.manager.start()
    try:
        job, _ = _moved_job(env, store, "video.mp4", "/old/video.mp4")
        job_dir = store.job_dir(job.id)
        (job_dir / "video.zh.vtt").write_text("WEBVTT")
        (job_dir / "media.json").write_text(
            json.dumps(
                {
                    "video_path": "/old/video.mp4",
                    "subtitle_paths": ["/old/video.zh.vtt", "/old/gone.vtt"],
                }
            )
        )
        (job_dir / "transcript.json").unlink()

        _retry_to_done(env, job.id)

        data = json.loads((job_dir / "media.json").read_text())
        assert [Path(p) for p in data["subtitle_paths"]] == [(job_dir / "video.zh.vtt").resolve()]
    finally:
        env.manager.stop()


# ── 提交与删除互斥 ────────────────────────────────────────────────────


def test_cancel_and_delete_during_submit_do_not_resurrect(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(settings, store)  # 不启动工作线程
    entered, release = threading.Event(), threading.Event()
    real_save = store.save

    def slow_save(j: Job) -> None:
        if not entered.is_set():
            entered.set()
            release.wait(timeout=5)
        real_save(j)

    monkeypatch.setattr(store, "save", slow_save)
    submit = Race(lambda: env.manager.submit(YT_URL))
    assert entered.wait(timeout=5)
    job_id = store.list()[0].id

    def cancel_and_delete() -> None:
        env.manager.cancel(job_id)
        env.manager.delete(job_id)

    remove = Race(cancel_and_delete)
    time.sleep(0.2)
    release.set()
    submit.join()
    remove.join()

    assert submit.error is None and remove.error is None
    assert dir_names(settings) == set()


def test_upload_registers_under_lock_but_moves_file_outside_it(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = Env(settings, store)
    staged = settings.data_dir / "a.part"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(b"v")
    seen: dict[str, object] = {}
    real_move, real_write = shutil.move, store._write

    def move(src: Path, dst: Path) -> object:
        seen["locked_during_move"] = env.manager._lock.locked()
        seen["listed_during_move"] = store.list()
        return real_move(src, dst)

    def write(job: Job) -> None:
        seen.setdefault("locked_on_write", env.manager._lock.locked())
        real_write(job)

    monkeypatch.setattr(shutil, "move", move)
    monkeypatch.setattr(store, "_write", write)
    env.manager.submit_upload("a.mp4", staged, MediaProbe(1.0, True, True))
    assert seen == {
        "locked_during_move": False,
        "listed_during_move": [],
        "locked_on_write": True,
    }


def test_stop_rewrite_to_interrupted_excludes_delete(
    settings: Settings, store: JobStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    started = threading.Event()

    class CancellableSource(FakeVideoSource):
        def download(self, meta, dest_dir, progress, cancel):  # type: ignore[no-untyped-def]
            started.set()
            wait_until(lambda: cancel.cancelled)
            cancel.raise_if_cancelled()
            return super().download(meta, dest_dir, progress, cancel)

    env = Env(settings, store, source=CancellableSource())
    env.manager.start()
    job = env.manager.submit(YT_URL)
    assert started.wait(timeout=5)

    entered, release = threading.Event(), threading.Event()
    real_save = store.save

    def slow_save(j: Job) -> None:
        if j.error is not None and j.error.code == ErrorCode.INTERRUPTED:
            entered.set()
            release.wait(timeout=4)
        real_save(j)

    monkeypatch.setattr(store, "save", slow_save)
    stop = Race(env.manager.stop)
    assert entered.wait(timeout=5)
    delete = Race(lambda: env.manager.delete(job.id))
    time.sleep(0.2)
    assert delete.thread.is_alive()
    release.set()
    stop.join()
    delete.join()

    assert delete.error is None
    assert dir_names(settings) == set()


# ── 文件系统错误与异常目录 ────────────────────────────────────────────


@pytest.mark.parametrize(
    "errno_,code",
    [(errno.ENOSPC, ErrorCode.INSUFFICIENT_STORAGE), (errno.EACCES, ErrorCode.INTERNAL)],
)
def test_delete_rename_failure_is_reported(
    env: Env, store: JobStore, monkeypatch: pytest.MonkeyPatch, errno_: int, code: ErrorCode
) -> None:
    job = done_job(env)

    def boom(*args: object) -> None:
        raise OSError(errno_, "boom")

    with monkeypatch.context() as m:
        m.setattr(os, "rename", boom)
        with pytest.raises(VidLensError) as err:
            env.manager.delete(job.id)
    assert err.value.code == code
    assert env.manager.get(job.id).status == JobStatus.DONE


def test_delete_with_leftover_trash_of_same_name(env: Env, settings: Settings) -> None:
    job = done_job(env)
    leftover = settings.jobs_dir / f".trash-{job.id}"
    leftover.mkdir()
    (leftover / "x").write_text("x")

    env.manager.delete(job.id)

    assert dir_names(settings) == {leftover.name}


def test_delete_symlinked_job_dir_removes_only_the_link(
    env: Env, settings: Settings, store: JobStore
) -> None:
    job = done_job(env)
    real = settings.data_dir / "elsewhere"
    store.job_dir(job.id).rename(real)
    os.symlink(real, store.job_dir(job.id))

    env.manager.delete(job.id)

    assert dir_names(settings) == set()
    assert (real / "job.json").exists()


def test_startup_removes_symlinked_trash(settings: Settings, store: JobStore) -> None:
    real = settings.data_dir / "elsewhere"
    real.mkdir(parents=True)
    (real / "keep").write_text("k")
    settings.jobs_dir.mkdir(parents=True, exist_ok=True)
    os.symlink(real, settings.jobs_dir / ".trash-20260101-000000-aaaaaa")
    env = Env(settings, store)
    env.manager.start()
    env.manager.stop()
    assert dir_names(settings) == set()
    assert (real / "keep").exists()


@pytest.mark.parametrize("content", [b"{", b"\xff\xfe"])
def test_corrupt_job_json_raises_vidlens_error(env: Env, store: JobStore, content: bytes) -> None:
    job = done_job(env)
    (store.job_dir(job.id) / "job.json").write_bytes(content)
    with pytest.raises(VidLensError) as err:
        env.manager.get(job.id)
    assert err.value.code == ErrorCode.INTERNAL
