"""数据目录独占：重复启动不得影响正在运行的服务（真实双进程）。"""

import errno
import fcntl
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from vidlens.instance_lock import LOCK_NAME, DataDirInUseError, lock_data_dir
from vidlens.models import Job, JobStatus, Platform

JOB_ID = "20261223-100000-abcdef"
WAIT_S = 60.0

Launch = Callable[[Path, int], subprocess.Popen[str]]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def launch() -> Iterator[Launch]:
    procs: list[subprocess.Popen[str]] = []

    def _launch(data_dir: Path, port: int) -> subprocess.Popen[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("VIDLENS_")}
        env["VIDLENS_DATA_DIR"] = str(data_dir)
        proc = subprocess.Popen(
            [sys.executable, "-m", "vidlens", "--port", str(port)],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        procs.append(proc)
        return proc

    yield _launch
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.communicate()


def _wait_ready(proc: subprocess.Popen[str], port: int) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        assert proc.poll() is None, proc.communicate()[1]
        try:
            with opener.open(f"http://127.0.0.1:{port}/api/jobs", timeout=5):
                return
        except OSError:
            time.sleep(0.05)
    raise AssertionError("服务未在限定时间内启动")


def _write_running_job(data_dir: Path) -> Path:
    now = datetime.now(UTC)
    job = Job(
        id=JOB_ID,
        input="x",
        url="https://www.youtube.com/watch?v=x",
        platform=Platform.YOUTUBE,
        status=JobStatus.RUNNING,
        created_at=now,
        updated_at=now,
    )
    path = data_dir / "jobs" / JOB_ID / "job.json"
    path.parent.mkdir(parents=True)
    path.write_text(job.model_dump_json())
    return path


@pytest.mark.parametrize("same_port", [True, False])
def test_second_instance_leaves_running_job_alone(
    tmp_path: Path, launch: Launch, same_port: bool
) -> None:
    port = _free_port()
    _wait_ready(launch(tmp_path, port), port)
    # 第一个服务启动完成后才写入：代表它正在运行的任务与正在接收的上传
    job_file = _write_running_job(tmp_path)
    before = job_file.read_bytes()
    staged = tmp_path / "uploads" / "in-progress.part"
    staged.parent.mkdir(exist_ok=True)
    staged.write_bytes(b"data")

    second = launch(tmp_path, port if same_port else _free_port())
    _, stderr = second.communicate(timeout=WAIT_S)

    assert second.returncode == 1
    assert "正在被另一个 VidLens 使用" in stderr
    assert "Traceback" not in stderr
    assert job_file.read_bytes() == before
    assert staged.exists()


def test_restart_after_kill_recovers_interrupted_job(tmp_path: Path, launch: Launch) -> None:
    port = _free_port()
    first = launch(tmp_path, port)
    _wait_ready(first, port)
    job_file = _write_running_job(tmp_path)
    first.send_signal(signal.SIGKILL)
    first.wait(timeout=WAIT_S)

    _wait_ready(launch(tmp_path, port), port)

    job = json.loads(job_file.read_text())
    assert job["status"] == "failed"
    assert job["error"]["code"] == "INTERRUPTED"


def test_unfinished_request_does_not_block_restart(tmp_path: Path, launch: Launch) -> None:
    """重启时旧进程不能无限期等待没发完的请求，否则一直占着锁，新进程起不来。"""
    port = _free_port()
    first = launch(tmp_path, port)
    _wait_ready(first, port)
    with socket.create_connection(("127.0.0.1", port)) as conn:
        conn.sendall(
            f"POST /api/jobs HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Content-Type: application/json\r\nContent-Length: 100\r\n\r\n{".encode()
        )
        time.sleep(0.5)  # 让服务读到请求头；没读到只会让本用例变宽松，不会误报
        first.send_signal(signal.SIGTERM)
        first.wait(timeout=20)
        _wait_ready(launch(tmp_path, port), port)


def test_lock_is_exclusive_and_released_on_exit(tmp_path: Path) -> None:
    data_dir = tmp_path / "new" / "data"
    with lock_data_dir(data_dir):
        with pytest.raises(DataDirInUseError), lock_data_dir(data_dir):
            pass
        with lock_data_dir(tmp_path / "other"):
            pass
    # 删掉锁文件会让先后两个进程锁住不同的文件
    assert (data_dir / LOCK_NAME).exists()
    with lock_data_dir(data_dir):
        pass


def test_unsupported_filesystem_still_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def unsupported(*_: object) -> None:
        raise OSError(errno.ENOTSUP, "Operation not supported")

    monkeypatch.setattr(fcntl, "flock", unsupported)
    entered = False
    with caplog.at_level(logging.WARNING, logger="vidlens"), lock_data_dir(tmp_path):
        entered = True
    assert entered
    assert "不支持文件锁" in caplog.text


def test_child_process_does_not_keep_lock(tmp_path: Path) -> None:
    """服务启动的 ffmpeg、codex 等子进程比服务活得久时，不得占着锁。"""
    with lock_data_dir(tmp_path):
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            close_fds=False,
        )
    try:
        with lock_data_dir(tmp_path):
            pass
    finally:
        child.communicate()
