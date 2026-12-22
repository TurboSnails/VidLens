"""任务存储：管理任务目录与 job.json 的原子读写。"""

import builtins
import errno
import logging
import os
import re
import shutil
import string
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from pydantic import TypeAdapter

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    Frame,
    Job,
    JobStatus,
    LlmProvider,
    ResolvedLink,
    Transcript,
    VideoMeta,
)

logger = logging.getLogger(__name__)

_ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[a-z0-9]{6}$")

_ALPHANUM = string.ascii_lowercase + string.digits

_TRASH_PREFIX = ".trash-"


def _fs_error(exc: OSError, action: str) -> VidLensError:
    """把文件系统错误转成给用户看的业务异常。"""
    if exc.errno in (errno.ENOSPC, errno.EDQUOT):
        return VidLensError(ErrorCode.INSUFFICIENT_STORAGE, f"磁盘空间不足，{action}失败")
    logger.warning("%s失败", action, exc_info=exc)
    return VidLensError(ErrorCode.INTERNAL, f"读写任务目录出错，{action}失败")


def _random_suffix(n: int = 6) -> str:
    import random

    return "".join(random.choices(_ALPHANUM, k=n))


def _new_id() -> str:
    now = datetime.now(UTC)
    return now.strftime("%Y%m%d-%H%M%S-") + _random_suffix()


def _validate_id(job_id: str) -> None:
    """校验 ID 格式，防止路径穿越。"""
    if not _ID_PATTERN.match(job_id):
        raise VidLensError(ErrorCode.NOT_FOUND, f"任务不存在：{job_id!r}")


def _read_artifact[T](path: Path, label: str, parse: Callable[[str], T]) -> tuple[str, T]:
    """读取并校验原任务的产物，返回 (原文, 解析结果)。"""
    try:
        text = path.read_text(encoding="utf-8")
        return text, parse(text)
    except (OSError, ValueError) as exc:
        raise VidLensError(
            ErrorCode.INVALID_STATE, f"原任务的{label}缺失或已损坏，无法重新分析"
        ) from exc


def _parse_frames(text: str) -> list[Frame]:
    return TypeAdapter(list[Frame]).validate_json(text)


def _frame_source(job_dir: Path, relative: str) -> Path:
    """校验 frames.json 中的路径（不可信），返回解析符号链接后的截图文件。

    必须是 frames/ 下的相对路径，且实际文件位于原任务目录的 frames/ 内。
    """
    parts = Path(relative).parts
    try:
        if len(parts) >= 2 and parts[0] == "frames" and ".." not in parts:
            target = (job_dir / relative).resolve(strict=True)
            if target.is_relative_to(job_dir.resolve() / "frames") and target.is_file():
                return target
    except (OSError, RuntimeError, ValueError):
        pass
    raise VidLensError(ErrorCode.INVALID_STATE, "原任务的截图缺失或路径异常，无法重新分析")


class JobStore:
    """任务 JSON 读写，原子写入，内部加锁。"""

    def __init__(self, jobs_dir: Path) -> None:
        self._jobs_dir = jobs_dir
        self._lock = threading.Lock()

    # ------------------------------------------------------------------
    # 公共接口
    # ------------------------------------------------------------------

    def create(self, input: str, link: ResolvedLink) -> Job:
        """创建新任务，状态 queued，原子写 job.json。"""
        now = datetime.now(UTC)
        job_id = _new_id()
        job = Job(
            id=job_id,
            input=input,
            url=link.url,
            platform=link.platform,
            status=JobStatus.QUEUED,
            created_at=now,
            updated_at=now,
        )
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self.job_dir(job_id).mkdir(parents=True, exist_ok=True)
        self._write(job)
        return job

    def create_upload(self, display_name: str) -> Job:
        """创建本地上传任务，状态 queued，原子写 job.json。"""
        job = self.draft_upload(display_name)
        self._write(job)
        return job

    def draft_upload(self, display_name: str) -> Job:
        """建好上传任务的目录但不写 job.json：文件就位后由调用方 save，此前任务不可见。

        url = "local:<display_name>"，platform = LOCAL。
        meta 由 JobManager.submit_upload 在移动文件后写入。
        """
        from vidlens.models import Platform

        now = datetime.now(UTC)
        job_id = _new_id()
        job = Job(
            id=job_id,
            input=display_name,
            url=f"local:{display_name}",
            platform=Platform.LOCAL,
            status=JobStatus.QUEUED,
            created_at=now,
            updated_at=now,
        )
        self._jobs_dir.mkdir(parents=True, exist_ok=True)
        self.job_dir(job_id).mkdir(parents=True, exist_ok=True)
        return job

    def get(self, job_id: str) -> Job:
        """读取任务；不存在 → NOT_FOUND，job.json 无法解析 → INTERNAL。"""
        _validate_id(job_id)
        path = self._job_path(job_id)
        with self._lock:
            if not path.exists():
                raise VidLensError(ErrorCode.NOT_FOUND, f"任务不存在：{job_id}")
            try:
                return Job.model_validate_json(path.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise VidLensError(ErrorCode.INTERNAL, f"任务数据已损坏：{job_id}") from exc

    def save(self, job: Job) -> None:
        """更新 updated_at 并原子写。"""
        job = job.model_copy(update={"updated_at": datetime.now(UTC)})
        self._write(job)

    def list(self, limit: int = 50) -> list[Job]:
        """按创建时间倒序返回，最多 limit 条。"""
        return self.list_all()[:limit]

    def list_all(self) -> builtins.list[Job]:
        """按创建时间倒序返回全部任务；只认任务 ID 格式的目录（忽略删除中的目录）。"""
        jobs: list[Job] = []
        if not self._jobs_dir.exists():
            return jobs
        with self._lock:
            for d in self._jobs_dir.iterdir():
                if not _ID_PATTERN.fullmatch(d.name) or not d.is_dir():
                    continue
                p = d / "job.json"
                if not p.exists():
                    continue
                try:
                    jobs.append(Job.model_validate_json(p.read_text(encoding="utf-8")))
                except Exception:
                    continue
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs

    def create_reanalysis(self, source: Job, provider: LlmProvider) -> Job:
        """复制 source 的视频信息、转写与截图，创建一个 queued 的新任务。

        任何一项缺失、无法解析或路径越界 → INVALID_STATE，不留下新任务。
        job.json 最后写：没有它的目录不会被列出或恢复（design D3）。
        调用方负责保证复制期间 source 不被删除。
        """
        source_dir = self.job_dir(source.id)
        meta_text, meta = _read_artifact(
            source_dir / "meta.json", "视频信息", VideoMeta.model_validate_json
        )
        transcript_text, _ = _read_artifact(
            source_dir / "transcript.json", "转写", Transcript.model_validate_json
        )
        frames_text = "[]"
        images: list[tuple[Path, str]] = []
        if not meta.audio_only:
            frames_text, frames = _read_artifact(
                source_dir / "frames.json", "截图列表", _parse_frames
            )
            images = [(_frame_source(source_dir, f.path), f.path) for f in frames]

        now = datetime.now(UTC)
        job = Job(
            id=_new_id(),
            input=source.input,
            url=source.url,
            platform=source.platform,
            status=JobStatus.QUEUED,
            meta=meta,
            created_at=now,
            updated_at=now,
            llm_provider=provider,
            source_job_id=source.source_job_id or source.id,
        )
        job_dir = self.job_dir(job.id)
        try:
            job_dir.mkdir(parents=True)
        except OSError as exc:
            raise _fs_error(exc, "重新分析") from exc
        try:
            (job_dir / "meta.json").write_text(meta_text, encoding="utf-8")
            (job_dir / "transcript.json").write_text(transcript_text, encoding="utf-8")
            (job_dir / "frames.json").write_text(frames_text, encoding="utf-8")
            for image, relative in images:
                dest = job_dir / relative
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(image, dest)
            self._write(job)
        except BaseException as exc:
            shutil.rmtree(job_dir, ignore_errors=True)
            if isinstance(exc, OSError):
                raise _fs_error(exc, "重新分析") from exc
            raise
        return job

    def trash(self, job_id: str) -> Path:
        """把任务目录原子改名为 .trash-<id>（改名后任务即不可见），返回新路径。"""
        path = self.job_dir(job_id)
        target = self._jobs_dir / f"{_TRASH_PREFIX}{job_id}"
        with self._lock:
            # 上次没删完的同名目录还在：换个后缀，不影响本次删除
            if os.path.lexists(target):
                target = target.with_name(f"{target.name}-{_random_suffix()}")
            try:
                os.rename(path, target)
            except OSError as exc:
                raise _fs_error(exc, "删除") from exc
        return target

    def purge(self, path: Path) -> None:
        """递归删除改名后的目录；失败只记警告，下次启动时再清理。"""
        try:
            if path.is_symlink():
                path.unlink()  # 只移除链接，不动目标
            else:
                shutil.rmtree(path)
        except OSError:
            logger.warning("删除任务目录失败，下次启动时清理：%s", path, exc_info=True)

    def purge_trash(self) -> None:
        """清理上次没删完的目录。"""
        for path in self._jobs_dir.glob(f"{_TRASH_PREFIX}*"):
            self.purge(path)

    def job_dir(self, job_id: str) -> Path:
        """返回任务目录路径（不校验 ID 格式，用于内部调用）。"""
        _validate_id(job_id)
        return self._jobs_dir / job_id

    # ------------------------------------------------------------------
    # 私有
    # ------------------------------------------------------------------

    def _job_path(self, job_id: str) -> Path:
        return self._jobs_dir / job_id / "job.json"

    def _write(self, job: Job) -> None:
        path = self._job_path(job.id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with self._lock:
            tmp.write_text(job.model_dump_json(indent=2), encoding="utf-8")
            os.replace(tmp, path)
