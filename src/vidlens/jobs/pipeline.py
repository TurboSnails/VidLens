"""流水线编排：串起各阶段，管理进度、取消与错误处理。"""

import logging
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Job,
    JobStage,
    JobStatus,
    StageTiming,
    Transcript,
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
    ) -> None:
        self._settings = settings
        self._source = source
        self._transcriber = transcriber
        self._frames = frames
        self._analyzer = analyzer
        self._renderer = renderer

    def run(self, job: Job, store: JobStore, cancel: CancelToken) -> None:
        """运行整个流水线；结束后（成功/失败/取消）更新 job 状态。"""
        job_dir = store.job_dir(job.id)
        job_dir.mkdir(parents=True, exist_ok=True)

        # 进度节流：同一整数不重复写
        last_pct: list[int] = [-1]

        def set_progress(pct: int, stage: JobStage, message: str = "") -> None:
            pct = max(last_pct[0], min(100, pct))
            if pct == last_pct[0] and job.stage == stage and job.stage_message == message:
                return
            last_pct[0] = pct
            job.__dict__.update(dict(progress=pct, stage=stage, stage_message=message))
            store.save(job)

        def start_stage(stage: JobStage) -> None:
            job.stage_timings[stage] = StageTiming(started_at=datetime.now(UTC))
            job.__dict__["stage"] = stage
            store.save(job)

        def finish_stage(stage: JobStage) -> None:
            if stage in job.stage_timings:
                timing = job.stage_timings[stage]
                job.stage_timings[stage] = StageTiming(
                    started_at=timing.started_at,
                    finished_at=datetime.now(UTC),
                )
            store.save(job)

        # 把 job 状态改为 running
        job.__dict__["status"] = JobStatus.RUNNING
        store.save(job)

        try:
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

            job.__dict__["meta"] = meta
            finish_stage(JobStage.RESOLVING)
            set_progress(5, JobStage.RESOLVING, "链接解析完成")

            cancel.raise_if_cancelled()

            # ── 阶段 2：downloading (5–40) ─────────────────────────
            start_stage(JobStage.DOWNLOADING)
            set_progress(5, JobStage.DOWNLOADING, "准备下载…")

            media_path = job_dir / "media.json"
            media: DownloadedMedia | None = None

            if media_path.exists():
                _m = DownloadedMedia.model_validate_json(media_path.read_text(encoding="utf-8"))
                if _m.video_path.exists():
                    media = _m

            if media is None:

                def _dl_progress(fraction: float, message: str) -> None:
                    pct = 5 + int(fraction * 35)
                    set_progress(pct, JobStage.DOWNLOADING, message)

                media = self._source.download(meta, job_dir, _dl_progress, cancel)
                media_path.write_text(media.model_dump_json(indent=2), encoding="utf-8")
            else:
                set_progress(40, JobStage.DOWNLOADING, "复用已下载的视频")

            finish_stage(JobStage.DOWNLOADING)
            set_progress(40, JobStage.DOWNLOADING, "下载完成")

            cancel.raise_if_cancelled()

            # ── 阶段 3：transcribing ∥ extracting_frames (40–70) ───
            start_stage(JobStage.TRANSCRIBING)
            set_progress(40, JobStage.TRANSCRIBING, "开始转写与截帧…")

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
            if frames_path.exists():
                import json as _json

                _fdata = _json.loads(frames_path.read_text(encoding="utf-8"))
                _frames_cand = [Frame.model_validate(f) for f in _fdata]
                if all((job_dir / f.path).exists() for f in _frames_cand):
                    existing_frames = _frames_cand

            # 转写与抽帧并行
            transcribe_progress: list[float] = [0.0]
            frames_progress: list[float] = [0.0]

            def _update_parallel_progress() -> None:
                avg = (transcribe_progress[0] + frames_progress[0]) / 2.0
                pct = 40 + int(avg * 30)
                msg = "转写与截帧并行处理中…"
                set_progress(pct, JobStage.TRANSCRIBING, msg)

            def _do_transcribe() -> Transcript:
                def _prog(f: float, msg: str) -> None:
                    transcribe_progress[0] = f
                    _update_parallel_progress()

                return self._transcriber.transcribe(media, _prog, cancel)

            def _do_extract_frames() -> list[Frame]:
                def _prog(f: float, msg: str) -> None:
                    frames_progress[0] = f
                    _update_parallel_progress()

                frames_dir.mkdir(parents=True, exist_ok=True)
                return self._frames.extract(
                    media.video_path,
                    frames_dir,
                    meta.duration_s,
                    _prog,
                    cancel,
                )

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

                # 等待完成，重新抛出异常
                new_transcript = t_future.result() if t_future is not None else transcript
                new_frames = f_future.result() if f_future is not None else existing_frames

            transcript = new_transcript
            frame_list = new_frames if new_frames is not None else []

            if t_future is not None and transcript is not None:
                transcript_path.write_text(transcript.model_dump_json(indent=2), encoding="utf-8")
            if f_future is not None:
                import json as _json

                frames_path.write_text(
                    _json.dumps([f.model_dump() for f in frame_list], indent=2, ensure_ascii=False),
                    encoding="utf-8",
                )

            finish_stage(JobStage.TRANSCRIBING)
            set_progress(70, JobStage.TRANSCRIBING, "转写与截帧完成")

            cancel.raise_if_cancelled()

            # ── 阶段 4：analyzing (70–95) ───────────────────────────
            start_stage(JobStage.ANALYZING)
            set_progress(70, JobStage.ANALYZING, "正在分析…")

            analysis_path = job_dir / "analysis.json"

            def _analysis_progress(fraction: float, message: str) -> None:
                pct = 70 + int(fraction * 25)
                set_progress(pct, JobStage.ANALYZING, message)

            analyzed_at = datetime.now(UTC)
            analysis = self._analyzer.analyze(meta, transcript, frame_list, job_dir)  # type: ignore[arg-type]
            analysis_path.write_text(analysis.model_dump_json(indent=2), encoding="utf-8")

            finish_stage(JobStage.ANALYZING)
            set_progress(95, JobStage.ANALYZING, "分析完成")

            cancel.raise_if_cancelled()

            # ── 阶段 5：rendering (95–100) ──────────────────────────
            start_stage(JobStage.RENDERING)
            set_progress(95, JobStage.RENDERING, "正在生成文档…")

            self._renderer.render(meta, transcript, frame_list, analysis, job_dir, analyzed_at)  # type: ignore[arg-type]

            finish_stage(JobStage.RENDERING)
            set_progress(100, JobStage.RENDERING, "文档生成完成")

            # ── 成功 ────────────────────────────────────────────────
            job.__dict__.update(
                dict(
                    status=JobStatus.DONE,
                    video_type=analysis.video_type,
                    recommendation=analysis.recommendation,
                )
            )
            store.save(job)

            # 清理原视频
            if not self._settings.keep_video:
                if media.video_path.exists():
                    media.video_path.unlink()
                media_path_to_del = job_dir / "media.json"
                if media_path_to_del.exists():
                    media_path_to_del.unlink()

        except JobCancelled:
            job.__dict__["status"] = JobStatus.CANCELLED
            store.save(job)

        except VidLensError as exc:
            from vidlens.models import JobError

            job.__dict__.update(
                dict(
                    status=JobStatus.FAILED,
                    error=JobError(code=exc.code, message=exc.message),
                )
            )
            store.save(job)

        except Exception as exc:
            from vidlens.models import JobError

            logger.error("Pipeline 意外异常：%s", traceback.format_exc())
            job.__dict__.update(
                dict(
                    status=JobStatus.FAILED,
                    error=JobError(
                        code=ErrorCode.INTERNAL,
                        message=f"内部错误（{type(exc).__name__}）",
                    ),
                )
            )
            store.save(job)
