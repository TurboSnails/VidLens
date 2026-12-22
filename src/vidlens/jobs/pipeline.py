"""流水线编排：串起各阶段，管理进度、取消与错误处理。"""

import logging
import threading
import time
from collections.abc import Mapping
from concurrent.futures import FIRST_EXCEPTION, Future, ThreadPoolExecutor, wait
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import (
    LLM_PROVIDER_NAMES,
    CancelToken,
    DownloadedMedia,
    Frame,
    Job,
    JobStage,
    JobStatus,
    LlmProvider,
    StageTiming,
    Transcript,
    VideoMeta,
)
from vidlens.stages import (
    Analyzer,
    FrameExtractor,
    ReportRenderer,
    Transcriber,
    VideoSource,
)

from .store import JobStore

logger = logging.getLogger(__name__)


class _LinkedToken(CancelToken):
    """取消令牌，联动父令牌：父令牌取消时本令牌也视为已取消。"""

    def __init__(self, parent: CancelToken) -> None:
        super().__init__()
        self._parent = parent

    @property
    def cancelled(self) -> bool:
        return self._event.is_set() or self._parent.cancelled

    def raise_if_cancelled(self) -> None:
        if self.cancelled:
            raise JobCancelled()


def _analysis_label(provider: LlmProvider, settings: Settings) -> str:
    """文档头部「分析模型」的显示名：模型来源 + 配置的模型名（Codex 未配置时只写来源）。"""
    name = LLM_PROVIDER_NAMES[provider]
    model = {
        LlmProvider.CODEX: settings.codex_model,
        LlmProvider.GEMINI: settings.gemini_model,
        LlmProvider.CLAUDE: settings.model,
    }[provider]
    return f"{name}（{model}）" if model else name


def _find_in_job_dir(job_dir: Path, name: str) -> Path | None:
    """数据目录搬过位置后，按文件名在本任务目录（含 upload/）里重新找媒体文件。

    name 取自 media.json（不可信）：只认末段；必须是任务目录内的普通文件，且不是任务记录。
    """
    if Path(name).suffix.lower() in (".json", ".tmp"):
        return None
    root = job_dir.resolve()
    for candidate in (job_dir / "upload" / name, job_dir / name):
        if candidate.is_symlink() or not candidate.is_file():
            continue
        target = candidate.resolve()
        if target.is_relative_to(root):
            return target
    return None


def _load_media(job_dir: Path) -> DownloadedMedia | None:
    """读取 media.json；记录的路径失效时重新定位并更新记录。找不到返回 None。"""
    media_path = job_dir / "media.json"
    if not media_path.exists():
        return None
    media = DownloadedMedia.model_validate_json(media_path.read_text(encoding="utf-8"))
    if media.video_path.exists():
        return media
    video = _find_in_job_dir(job_dir, media.video_path.name)
    if video is None:
        return None
    subtitles = [
        found
        for p in media.subtitle_paths
        if (found := p if p.exists() else _find_in_job_dir(job_dir, p.name)) is not None
    ]
    media = DownloadedMedia(video_path=video, subtitle_paths=subtitles)
    media_path.write_text(media.model_dump_json(indent=2), encoding="utf-8")
    return media


# 分析在后台线程中运行时，主流程检查取消的间隔（秒）
_CANCEL_POLL_S = 0.2


def _run_analysis(
    analyzer: Analyzer,
    meta: VideoMeta,
    transcript: Transcript,
    frames: list[Frame],
    job_dir: Path,
    cancel: CancelToken,
    job_id: str,
) -> VideoAnalysis:
    """在守护线程中调用分析器，主流程轮询取消（design D2）。

    取消时立即抛 JobCancelled，不再等待该线程：Claude / Gemini 已发出的请求无法撤回，
    线程稍后结束时结果或异常留在本函数的局部容器里被丢弃。不用 ThreadPoolExecutor，
    因为它在 shutdown 与解释器退出时会等待线程结束。
    """
    done = threading.Event()
    box: dict[str, Any] = {}

    def _target() -> None:
        try:
            box["result"] = analyzer.analyze(meta, transcript, frames, job_dir, cancel=cancel)
        except Exception as exc:  # 包括 JobCancelled，交给主流程处理
            box["error"] = exc
        finally:
            done.set()
            if cancel.cancelled and "error" in box:
                logger.debug("已放弃的分析调用结束：%r", box["error"])

    worker = threading.Thread(target=_target, daemon=True, name=f"vidlens-analyze-{job_id}")
    worker.start()
    while not done.wait(_CANCEL_POLL_S):
        cancel.raise_if_cancelled()
    # 完成与取消可能同时发生：结果写盘前再确认一次
    cancel.raise_if_cancelled()
    if "error" in box:
        raise box["error"]
    result: VideoAnalysis = box["result"]
    return result


class Pipeline:
    """把各阶段串起来运行一个任务。"""

    def __init__(
        self,
        settings: Settings,
        source: VideoSource,
        transcriber: Transcriber,
        frames: FrameExtractor,
        analyzer: Analyzer,
        renderer: ReportRenderer,
        analyzers: Mapping[LlmProvider, Analyzer] | None = None,
    ) -> None:
        self._settings = settings
        self._source = source
        self._transcriber = transcriber
        self._frames = frames
        self._analyzer = analyzer
        # 按任务的分析模型选择分析器；缺少对应项时退回 analyzer（design D6）
        self._analyzers: Mapping[LlmProvider, Analyzer] = analyzers or {}
        self._renderer = renderer

    def run(self, job: Job, store: JobStore, cancel: CancelToken) -> None:
        """运行整个流水线；结束后（成功/失败/取消）更新 job 状态。"""
        job_dir = store.job_dir(job.id)
        run_started = time.monotonic()
        provider = job.llm_provider or self._settings.llm_provider
        logger.info(
            "任务开始：id=%s 平台=%s 模型=%s",
            job.id,
            job.platform.value,
            _analysis_label(provider, self._settings),
        )

        # 进度节流：同一整数不重复写（issue 8：加锁防并发竞态）
        last_pct: list[int] = [-1]
        _progress_lock = threading.Lock()

        def set_progress(pct: int, stage: JobStage, message: str = "") -> None:
            with _progress_lock:
                pct = max(last_pct[0], min(100, pct))
                if pct == last_pct[0] and job.stage == stage and job.stage_message == message:
                    return
                last_pct[0] = pct
                job.progress = pct
                job.stage = stage
                job.stage_message = message
            store.save(job)

        def start_stage(stage: JobStage) -> None:
            job.stage_timings[stage] = StageTiming(started_at=datetime.now(UTC))
            job.stage = stage
            store.save(job)

        def finish_stage(stage: JobStage) -> None:
            if stage in job.stage_timings:
                timing = job.stage_timings[stage]
                finished_at = datetime.now(UTC)
                job.stage_timings[stage] = StageTiming(
                    started_at=timing.started_at,
                    finished_at=finished_at,
                )
                logger.info(
                    "阶段结束：id=%s 阶段=%s 耗时=%.1f秒",
                    job.id,
                    stage.value,
                    (finished_at - timing.started_at).total_seconds(),
                )
            store.save(job)

        def finish_open_stages() -> None:
            """关闭所有已开始但未结束的阶段计时（issue 3）。"""
            for stage in list(job.stage_timings.keys()):
                if job.stage_timings[stage].finished_at is None:
                    finish_stage(JobStage(stage))

        # 把 job 状态改为 running（manager 在锁内已设置，这里幂等写入）
        job.status = JobStatus.RUNNING
        store.save(job)

        # issue 11a: 在 try 外声明 media，确保清理时可访问
        media: DownloadedMedia | None = None

        try:
            # issue 11b: mkdir 移入 try，避免失败时 job 卡在 RUNNING
            job_dir.mkdir(parents=True, exist_ok=True)

            # ── 阶段 1：resolving (0–5) ─────────────────────────────
            start_stage(JobStage.RESOLVING)
            set_progress(0, JobStage.RESOLVING, "正在解析链接…")
            cancel.raise_if_cancelled()

            meta_path = job_dir / "meta.json"
            from vidlens.models import VideoMeta

            if meta_path.exists():
                meta = VideoMeta.model_validate_json(meta_path.read_text(encoding="utf-8"))
            else:
                from vidlens.models import ResolvedLink

                link = ResolvedLink(url=job.url, platform=job.platform)
                meta = self._source.resolve(link)
                meta_path.write_text(meta.model_dump_json(indent=2), encoding="utf-8")

            job.meta = meta
            finish_stage(JobStage.RESOLVING)
            set_progress(5, JobStage.RESOLVING, "链接解析完成")

            cancel.raise_if_cancelled()

            # ── 阶段 2：downloading (5–40) ─────────────────────────
            start_stage(JobStage.DOWNLOADING)
            set_progress(5, JobStage.DOWNLOADING, "准备下载…")

            media_path = job_dir / "media.json"
            audio_only = meta.audio_only

            transcript_path = job_dir / "transcript.json"
            frames_path = job_dir / "frames.json"
            frames_dir = job_dir / "frames"

            transcript: Transcript | None = None
            if transcript_path.exists():
                from vidlens.models import Transcript as _Transcript

                transcript = _Transcript.model_validate_json(
                    transcript_path.read_text(encoding="utf-8")
                )

            from vidlens.models import Frame

            existing_frames: list[Frame] | None = None
            if audio_only:
                # 纯音频没有画面：跳过截图，截图列表为空
                existing_frames = []
            elif frames_path.exists():
                import json as _json

                _fdata = _json.loads(frames_path.read_text(encoding="utf-8"))
                _frames_cand = [Frame.model_validate(f) for f in _fdata]
                if all((job_dir / f.path).exists() for f in _frames_cand):
                    existing_frames = _frames_cand

            media = _load_media(job_dir)

            # 视频不在但转写与截图都齐全（重新分析、清理后的重试）：不需要下载
            cached = transcript is not None and existing_frames is not None
            if media is None and not cached:

                def _dl_progress(fraction: float, message: str) -> None:
                    pct = 5 + int(fraction * 35)
                    set_progress(pct, JobStage.DOWNLOADING, message)

                media = self._source.download(meta, job_dir, _dl_progress, cancel)
                media_path.write_text(media.model_dump_json(indent=2), encoding="utf-8")
            elif media is not None:
                set_progress(40, JobStage.DOWNLOADING, "复用已下载的视频")
            else:
                set_progress(40, JobStage.DOWNLOADING, "复用已有的转写与截图")

            finish_stage(JobStage.DOWNLOADING)
            set_progress(40, JobStage.DOWNLOADING, "下载完成")

            cancel.raise_if_cancelled()

            # ── 阶段 3：transcribing ∥ extracting_frames (40–70) ───
            start_stage(JobStage.TRANSCRIBING)
            # issue 3: 也为 extracting_frames 记录开始时间（并行阶段）
            job.stage_timings[JobStage.EXTRACTING_FRAMES] = StageTiming(
                started_at=datetime.now(UTC)
            )
            store.save(job)
            set_progress(
                40,
                JobStage.TRANSCRIBING,
                "正在转写音频…" if audio_only else "开始转写与截帧…",
            )

            # issue 4: 共享内部令牌，支持并行任务互相取消
            internal_token = _LinkedToken(cancel)

            transcribe_progress: list[float] = [0.0]
            frames_progress: list[float] = [0.0]

            def _update_parallel_progress() -> None:
                avg = (transcribe_progress[0] + frames_progress[0]) / 2.0
                pct = 40 + int(avg * 30)
                msg = "正在转写音频…" if audio_only else "转写与截帧并行处理中…"
                set_progress(pct, JobStage.TRANSCRIBING, msg)

            def _do_transcribe() -> Transcript:
                assert media is not None  # 只有缺转写时才调用，此时一定已下载

                def _prog(f: float, msg: str) -> None:
                    transcribe_progress[0] = f
                    _update_parallel_progress()

                return self._transcriber.transcribe(media, _prog, internal_token)

            def _do_extract_frames() -> list[Frame]:
                assert media is not None

                def _prog(f: float, msg: str) -> None:
                    frames_progress[0] = f
                    _update_parallel_progress()

                frames_dir.mkdir(parents=True, exist_ok=True)
                return self._frames.extract(
                    media.video_path,
                    frames_dir,
                    meta.duration_s,
                    _prog,
                    internal_token,
                )

            t_error: Exception | None = None
            f_error: Exception | None = None
            # 初始化为缓存值，并行完成后更新
            new_transcript: Transcript | None = transcript
            new_frames: list[Frame] | None = existing_frames

            with ThreadPoolExecutor(max_workers=2) as executor:
                if transcript is None:
                    t_future = executor.submit(_do_transcribe)
                else:
                    transcribe_progress[0] = 1.0
                    t_future = None

                if existing_frames is None:
                    f_future = executor.submit(_do_extract_frames)
                else:
                    frames_progress[0] = 1.0
                    f_future = None

                # 任一侧先出错就立即取消另一侧，不必等它自然结束
                futures: list[Future[Any]] = [f for f in (t_future, f_future) if f is not None]
                if futures:
                    _, not_done = wait(futures, return_when=FIRST_EXCEPTION)
                    if not_done:
                        internal_token.cancel()

                if t_future is not None:
                    try:
                        new_transcript = t_future.result()
                    except Exception as exc:
                        t_error = exc
                        internal_token.cancel()

                if f_future is not None:
                    try:
                        new_frames = f_future.result()
                    except Exception as exc:
                        f_error = exc
                        internal_token.cancel()

            # 重新抛出真正的错误：一侧因另一侧失败被联动取消时，JobCancelled 不应掩盖原始错误
            errors = [e for e in (t_error, f_error) if e is not None]
            real_errors = [e for e in errors if not isinstance(e, JobCancelled)]
            first_error = real_errors[0] if real_errors else (errors[0] if errors else None)
            if first_error is not None:
                raise first_error

            # Transcript always set after parallel stage (None case raises via first_error)
            transcript = new_transcript
            assert transcript is not None
            frame_list = new_frames if new_frames is not None else []

            if t_future is not None and transcript is not None:
                transcript_path.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
            if f_future is not None or audio_only:
                import json as _json

                frames_path.write_text(
                    _json.dumps([f.model_dump() for f in frame_list], indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

            # 纯音频没有画面可依据：没有语音就无法分析，不调用模型
            if audio_only and not transcript.segments:
                raise VidLensError(ErrorCode.TRANSCRIBE_FAILED, "音频里没有识别到语音，无法分析")

            finish_stage(JobStage.TRANSCRIBING)
            finish_stage(JobStage.EXTRACTING_FRAMES)
            set_progress(
                70,
                JobStage.TRANSCRIBING,
                "转写完成（音频文件，无需截图）" if audio_only else "转写与截帧完成",
            )

            cancel.raise_if_cancelled()

            # ── 阶段 4：analyzing (70–95) ───────────────────────────
            start_stage(JobStage.ANALYZING)
            analyzer = self._analyzers.get(provider, self._analyzer)
            set_progress(70, JobStage.ANALYZING, f"正在用 {LLM_PROVIDER_NAMES[provider]} 分析…")

            analysis_path = job_dir / "analysis.json"

            analyzed_at = datetime.now(UTC)
            analysis = _run_analysis(
                analyzer, meta, transcript, frame_list, job_dir, cancel, job.id
            )
            analysis_path.write_text(analysis.model_dump_json(indent=2), encoding="utf-8")

            finish_stage(JobStage.ANALYZING)
            set_progress(95, JobStage.ANALYZING, "分析完成")

            cancel.raise_if_cancelled()

            # ── 阶段 5：rendering (95–100) ──────────────────────────
            start_stage(JobStage.RENDERING)
            set_progress(95, JobStage.RENDERING, "正在生成文档…")

            self._renderer.render(
                meta,
                transcript,
                frame_list,
                analysis,
                job_dir,
                analyzed_at,
                analyzed_by=_analysis_label(provider, self._settings),
            )

            finish_stage(JobStage.RENDERING)
            set_progress(100, JobStage.RENDERING, "文档生成完成")

            # ── 成功 ────────────────────────────────────────────────
            job.status = JobStatus.DONE
            job.video_type = analysis.video_type
            job.recommendation = analysis.recommendation
            store.save(job)

        except JobCancelled:
            finish_open_stages()
            job.status = JobStatus.CANCELLED
            store.save(job)

        except VidLensError as exc:
            from vidlens.models import JobError

            finish_open_stages()
            job.status = JobStatus.FAILED
            job.error = JobError(code=exc.code, message=exc.message)
            store.save(job)

        except Exception as exc:
            from vidlens.models import JobError

            logger.error("任务意外异常：id=%s", job.id, exc_info=True)
            finish_open_stages()
            job.status = JobStatus.FAILED
            job.error = JobError(
                code=ErrorCode.INTERNAL,
                message=f"内部错误（{type(exc).__name__}）",
            )
            store.save(job)

        total_s = time.monotonic() - run_started
        if job.status == JobStatus.FAILED and job.error is not None:
            # 并行阶段共用 job.stage=transcribing，截帧失败按错误码区分
            failed_stage = job.stage
            if job.error.code == ErrorCode.FRAMES_FAILED:
                failed_stage = JobStage.EXTRACTING_FRAMES
            # 说明放最后：可能是多行，日志只写首行
            logger.warning(
                "任务结束：id=%s 状态=failed 阶段=%s 错误码=%s 总耗时=%.1f秒 说明=%s",
                job.id,
                failed_stage.value if failed_stage else "-",
                job.error.code,
                total_s,
                job.error.message,
            )
        else:
            logger.info("任务结束：id=%s 状态=%s 总耗时=%.1f秒", job.id, job.status.value, total_s)

        # issue 11a: 清理原视频（单独 try/except，不影响任务最终状态）
        # 没有可用媒体时（跳过了下载），残留的 media.json 已失效，一并删掉
        if job.status == JobStatus.DONE and (media is None or not self._settings.keep_video):
            try:
                if media is not None and media.video_path.exists():
                    media.video_path.unlink()
                (job_dir / "media.json").unlink(missing_ok=True)
            except Exception:
                logger.warning("清理视频文件失败", exc_info=True)
