"""任务存储：管理任务目录与 job.json 的原子读写。"""

import os
import re
import string
import threading
from datetime import UTC, datetime
from pathlib import Path

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import Job, JobStatus, ResolvedLink

_ID_PATTERN = re.compile(r"^\d{8}-\d{6}-[a-z0-9]{6}$")

_ALPHANUM = string.ascii_lowercase + string.digits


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
        """创建本地上传任务，状态 queued，原子写 job.json。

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
        self._write(job)
        return job

    def get(self, job_id: str) -> Job:
        """读取任务；不存在 → VidLensError(NOT_FOUND)。"""
        _validate_id(job_id)
        path = self._job_path(job_id)
        with self._lock:
            if not path.exists():
                raise VidLensError(ErrorCode.NOT_FOUND, f"任务不存在：{job_id}")
            return Job.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, job: Job) -> None:
        """更新 updated_at 并原子写。"""
        job = job.model_copy(update={"updated_at": datetime.now(UTC)})
        self._write(job)

    def list(self, limit: int = 50) -> list[Job]:
        """按创建时间倒序返回，最多 limit 条。"""
        jobs: list[Job] = []
        if not self._jobs_dir.exists():
            return jobs
        with self._lock:
            for d in self._jobs_dir.iterdir():
                if not d.is_dir():
                    continue
                p = d / "job.json"
                if not p.exists():
                    continue
                try:
                    jobs.append(Job.model_validate_json(p.read_text(encoding="utf-8")))
                except Exception:
                    continue
        jobs.sort(key=lambda j: j.created_at, reverse=True)
        return jobs[:limit]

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
