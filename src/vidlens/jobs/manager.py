"""任务队列与工作线程管理。"""

import builtins
import contextlib
import logging
import queue
import shutil
import threading
from pathlib import Path

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    TERMINAL_STATUSES,
    CancelToken,
    DownloadedMedia,
    Job,
    JobError,
    JobStatus,
    LlmProvider,
    VideoMeta,
)
from vidlens.sources.local import MediaProbe
from vidlens.stages import LinkParser

from .pipeline import Pipeline
from .store import JobStore

logger = logging.getLogger(__name__)


class JobManager:
    """管理任务队列、工作线程、取消、重试、重新分析与删除。"""

    def __init__(
        self,
        settings: Settings,
        store: JobStore,
        pipeline: Pipeline,
        link_parser: LinkParser,
    ) -> None:
        self._settings = settings
        self._store = store
        self._pipeline = pipeline
        self._link_parser = link_parser

        self._queue: queue.Queue[str] = queue.Queue()
        self._worker: threading.Thread | None = None
        # 用户主动取消的运行中任务：服务停止时不得改写为 INTERRUPTED
        self._user_cancelled: set[str] = set()
        self._stop_event = threading.Event()

        # _lock 保护「领取任务 / cancel / retry / reanalyze / delete」的原子读改写：
        # - 工作线程在锁内重新读取状态、确认 QUEUED、置 RUNNING 并保存、登记 token
        # - cancel 在锁内重新读取状态再判断：QUEUED → cancelled；RUNNING → 触发 token
        # - retry / reanalyze / delete 互斥，避免删掉的任务又被写回来
        self._lock = threading.Lock()
        self._running_id: str | None = None
        self._running_token: CancelToken | None = None

        # 空闲通知：记录待处理任务数量（入队但未完成的）
        self._idle_event = threading.Event()
        self._idle_event.set()
        self._pending_lock = threading.Lock()
        self._pending_count = 0

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------

    def start(self) -> None:
        """启动时清理残留暂存文件、恢复中断任务，然后启动工作线程。"""
        self._cleanup_stale_uploads()
        self._store.purge_trash()
        self._recover()
        self._stop_event.clear()
        self._worker = threading.Thread(target=self._work_loop, daemon=True, name="vidlens-worker")
        self._worker.start()

    def stop(self) -> None:
        """停止工作线程；取消正在运行的任务（以 INTERRUPTED 结束，可重试）。"""
        # 先置停止标记再取消：任务即使立刻结束，工作线程也能看到标记并改写为 INTERRUPTED
        self._stop_event.set()
        with self._lock:
            if self._running_token is not None:
                self._running_token.cancel()
        # 唤醒阻塞的 get（哨兵不计入 pending）
        with contextlib.suppress(queue.Full):
            self._queue.put_nowait("__stop__")
        if self._worker is not None:
            self._worker.join(timeout=5)

    # ------------------------------------------------------------------
    # 操作接口
    # ------------------------------------------------------------------

    def submit(self, text: str, provider: LlmProvider | None = None) -> Job:
        """解析链接，创建任务并入队；解析失败直接抛出。

        provider 为本任务的分析模型，未指定时用配置默认值。
        """
        link = self._link_parser(text)
        # 建任务到入队之间不能插入取消 / 删除，否则 save 会把删掉的任务写回来
        with self._lock:
            job = self._store.create(text, link)
            job.llm_provider = provider or self._settings.llm_provider
            self._store.save(job)
            self._inc_pending()
            self._queue.put(job.id)
        return job

    def submit_upload(
        self,
        display_name: str,
        staged_path: Path,
        probe_result: MediaProbe,
        provider: LlmProvider | None = None,
    ) -> Job:
        """从已暂存的上传文件创建任务并入队。

        1. 建好 LOCAL 任务目录（还没有 job.json，任务不可见）。
        2. 把暂存文件移入 jobs/<id>/upload/source.<ext>。
        3. 预写 meta.json（title=去扩展名的显示名、duration、platform=local、
           audio_only=没有真实画面）。
        4. 预写 media.json（video_path=绝对路径）。
        5. 在锁内写 job.json（含标题与分析模型）并入队。

        staged_path 在此方法中被移动；调用方无需再删除。
        """
        from vidlens.models import Platform

        job = self._store.draft_upload(display_name)
        job_dir = self._store.job_dir(job.id)
        try:
            # 确定扩展名
            ext = Path(display_name).suffix.lower()
            if not ext:
                ext = staged_path.suffix.lower()

            # 移动暂存文件到任务目录
            upload_dir = job_dir / "upload"
            upload_dir.mkdir(parents=True, exist_ok=True)
            dest_path = upload_dir / f"source{ext}"
            shutil.move(staged_path, dest_path)

            # 预写 meta.json
            title = Path(display_name).stem or display_name
            meta = VideoMeta(
                url=f"local:{display_name}",
                platform=Platform.LOCAL,
                title=title,
                uploader=None,
                duration_s=probe_result.duration_s,
                # 没有真实画面（纯音频或只有封面图）→ 按音频处理
                audio_only=not probe_result.has_video,
            )
            (job_dir / "meta.json").write_text(meta.model_dump_json(indent=2), encoding="utf-8")

            # 预写 media.json
            media = DownloadedMedia(video_path=dest_path.resolve())
            (job_dir / "media.json").write_text(media.model_dump_json(indent=2), encoding="utf-8")

            job.meta = meta
            job.llm_provider = provider or self._settings.llm_provider
            # 文件移动可能较慢，已在锁外完成；锁内只登记和入队
            with self._lock:
                self._store.save(job)
                self._inc_pending()
                self._queue.put(job.id)
        except BaseException:
            # 任务尚未入队：撤销已建的任务目录，避免留下无法运行的孤儿任务
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
        return job

    def get(self, job_id: str) -> Job:
        return self._store.get(job_id)

    def list(self, limit: int = 50) -> list[Job]:
        return self._store.list(limit)

    def list_page(self, limit: int) -> tuple[builtins.list[Job], int]:
        """最近 limit 个任务与任务总数。"""
        jobs = self._store.list_all()
        return jobs[:limit], len(jobs)

    def versions(self, job_id: str) -> builtins.list[Job]:
        """同一视频的全部分析版本（含自己），按创建时间倒序。"""
        job = self._store.get(job_id)
        group = job.source_job_id or job.id
        return [j for j in self._store.list_all() if (j.source_job_id or j.id) == group]

    def reanalyze(self, job_id: str, provider: LlmProvider | None = None) -> Job:
        """以 done 任务的转写与截图新建任务并入队；provider 未指定时沿用原模型。"""
        with self._lock:
            source = self._store.get(job_id)
            if source.status != JobStatus.DONE:
                raise VidLensError(
                    ErrorCode.INVALID_STATE,
                    f"只能重新分析已完成的任务，当前状态：{source.status}",
                )
            job = self._store.create_reanalysis(
                source, provider or source.llm_provider or self._settings.llm_provider
            )
            self._inc_pending()
            self._queue.put(job.id)
        return job

    def delete(self, job_id: str) -> None:
        """删除已结束任务的整个目录；排队、运行或正在收尾的任务 → INVALID_STATE。"""
        with self._lock:
            job = self._store.get(job_id)
            if job.status not in TERMINAL_STATUSES:
                raise VidLensError(ErrorCode.INVALID_STATE, "任务正在排队或运行，请先取消再删除")
            if self._running_id == job_id:
                raise VidLensError(ErrorCode.INVALID_STATE, "任务正在收尾，请稍后再删除")
            trashed = self._store.trash(job_id)
        # 递归删除可能较慢，放在锁外
        self._store.purge(trashed)

    def cancel(self, job_id: str) -> Job:
        """取消任务：queued → 立即 cancelled；running → 触发 token；终态 → INVALID_STATE。

        与工作线程的「领取 → 置 running」共用同一把锁，保证原子性。
        """
        with self._lock:
            # 在锁内重新读取最新状态
            job = self._store.get(job_id)
            if job.status in TERMINAL_STATUSES:
                raise VidLensError(ErrorCode.INVALID_STATE, f"任务已结束（{job.status}），不能取消")

            if job.status == JobStatus.QUEUED:
                job.status = JobStatus.CANCELLED
                self._store.save(job)
                return self._store.get(job_id)

            # running（已在锁内，running_id/token 一定是最新的）
            if self._running_id == job_id and self._running_token is not None:
                self._user_cancelled.add(job_id)
                self._running_token.cancel()

        return self._store.get(job_id)

    def retry(self, job_id: str, provider: LlmProvider | None = None) -> Job:
        """重试 failed/cancelled 任务：清 error，重置 progress/stage，status queued，入队。

        provider 指定时换用该分析模型；未指定时沿用任务原来的模型（老任务用配置默认值）。
        已完成的下载、转写、截图由流水线复用。
        """
        with self._lock:
            job = self._store.get(job_id)
            if job.status not in (JobStatus.FAILED, JobStatus.CANCELLED):
                raise VidLensError(
                    ErrorCode.INVALID_STATE,
                    f"只能重试 failed 或 cancelled 任务，当前状态：{job.status}",
                )

            job.status = JobStatus.QUEUED
            job.stage = None
            job.progress = 0
            job.stage_message = ""
            job.error = None
            job.video_type = None
            job.recommendation = None
            job.llm_provider = provider or job.llm_provider or self._settings.llm_provider
            self._store.save(job)
            self._inc_pending()
            self._queue.put(job_id)
            return self._store.get(job_id)

    # ------------------------------------------------------------------
    # 测试辅助
    # ------------------------------------------------------------------

    def wait_idle(self, timeout: float | None = None) -> bool:
        """等待工作线程空闲（队列与当前任务都已处理完）。"""
        return self._idle_event.wait(timeout)

    # ------------------------------------------------------------------
    # 私有
    # ------------------------------------------------------------------

    def _cleanup_stale_uploads(self) -> None:
        """删除 uploads_dir 中残留的 .part 暂存文件（服务崩溃时遗留）。"""
        import contextlib

        uploads_dir = self._settings.uploads_dir
        if not uploads_dir.exists():
            return
        for p in uploads_dir.glob("*.part"):
            with contextlib.suppress(OSError):
                p.unlink(missing_ok=True)
                logger.info("清理残留暂存文件：%s", p)

    def _recover(self) -> None:
        """把 running 任务标记为失败/INTERRUPTED，把 queued 任务重新入队。"""
        jobs = self._store.list(limit=1000)
        # 按创建时间正序处理（最早的先入队）
        jobs_asc = sorted(jobs, key=lambda j: j.created_at)
        for job in jobs_asc:
            if job.status == JobStatus.RUNNING:
                job.status = JobStatus.FAILED
                job.error = JobError(
                    code=ErrorCode.INTERRUPTED,
                    message="服务重启，任务中断，可重试",
                )
                self._store.save(job)
            elif job.status == JobStatus.QUEUED:
                self._inc_pending()
                self._queue.put(job.id)

    def _inc_pending(self) -> None:
        with self._pending_lock:
            self._pending_count += 1
            self._idle_event.clear()

    def _dec_pending(self) -> None:
        with self._pending_lock:
            self._pending_count -= 1
            if self._pending_count <= 0:
                self._pending_count = 0
                self._idle_event.set()

    def _work_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                job_id = self._queue.get(timeout=1.0)
            except queue.Empty:
                continue

            # 哨兵：不计入 pending，直接退出
            if job_id == "__stop__":
                break

            try:
                # ── 原子领取：在 _lock 内重新读取状态，只有 QUEUED 才执行 ──
                token: CancelToken | None = None
                with self._lock:
                    try:
                        job = self._store.get(job_id)
                    except VidLensError:
                        continue  # 任务不存在，跳过

                    # 只在 QUEUED 时执行；其他状态（CANCELLED/DONE/FAILED/RUNNING）一律跳过
                    # 这同时解决了：
                    #   1. cancel 和领取的竞态（cancel 在同一把锁内改状态）
                    #   2. cancel→retry 产生的重复队列条目（第二次到时已是 DONE）
                    if job.status != JobStatus.QUEUED:
                        continue

                    token = CancelToken()
                    job.status = JobStatus.RUNNING
                    self._store.save(job)
                    self._running_id = job_id
                    self._running_token = token

                # ── 锁外运行 pipeline ────────────────────────────────────────
                try:
                    self._pipeline.run(job, self._store, token)
                except Exception:
                    logger.exception("工作线程意外异常（job_id=%s）", job_id)
                finally:
                    with self._lock:
                        self._running_id = None
                        self._running_token = None
                        user_cancelled = job_id in self._user_cancelled
                        self._user_cancelled.discard(job_id)
                    # issue 5: stop() 中断时，将 cancelled 改写为 failed/INTERRUPTED（可重试）；
                    # 用户主动取消的保持 cancelled
                    if self._stop_event.is_set() and not user_cancelled:
                        with self._lock, contextlib.suppress(VidLensError):
                            cur = self._store.get(job_id)
                            if cur.status == JobStatus.CANCELLED:
                                cur.status = JobStatus.FAILED
                                cur.error = JobError(
                                    code=ErrorCode.INTERRUPTED,
                                    message="服务停止，任务中断，可重试",
                                )
                                self._store.save(cur)
            finally:
                self._dec_pending()

        self._idle_event.set()
