"""ffmpeg/ffprobe 子进程薄封装。

失败抛 VidLensError（FRAMES_FAILED），带超时。
detect_scenes 和 grab_frame 支持可选取消（CancelToken）。
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
import time
from pathlib import Path

from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import CancelToken


def _run(
    args: list[str],
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    """运行子进程；超时或非零退出时抛 VidLensError(FRAMES_FAILED)。"""
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise VidLensError(ErrorCode.FRAMES_FAILED, f"找不到命令：{args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise VidLensError(ErrorCode.FRAMES_FAILED, f"命令超时：{' '.join(args[:3])}") from exc
    if result.returncode != 0:
        raise VidLensError(
            ErrorCode.FRAMES_FAILED,
            f"命令失败（退出码 {result.returncode}）：{' '.join(args[:4])}\n{result.stderr[:500]}",
        )
    return result


def probe_duration(path: Path) -> float | None:
    """返回视频时长（秒）；探测失败或无时长字段时返回 None。"""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_format",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return None
    if result.returncode != 0:
        return None
    try:
        data = json.loads(result.stdout)
        raw = data.get("format", {}).get("duration")
        if raw is None:
            return None
        return float(raw)
    except (json.JSONDecodeError, ValueError, TypeError):
        return None


def has_audio(path: Path) -> bool:
    """检查视频文件是否包含音轨；探测失败时返回 False。"""
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_streams",
                "-select_streams",
                "a",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    if result.returncode != 0:
        return False
    try:
        data = json.loads(result.stdout)
        streams = data.get("streams", [])
        return len(streams) > 0
    except (json.JSONDecodeError, TypeError):
        return False


def detect_scenes(
    path: Path,
    threshold: float,
    cancel: CancelToken | None = None,
    timeout: float | None = None,
) -> list[float]:
    """用 ffmpeg 场景切换滤镜检测切换时间点（秒）。

    使用 ``select='gt(scene,T)',showinfo`` 解析 stderr 中的 pts_time。
    支持取消（``cancel``）和超时（``timeout``）：触发时 kill 子进程。
    取消抛 ``JobCancelled``；超时抛 ``VidLensError(FRAMES_FAILED)``。
    """
    effective_timeout = timeout if timeout is not None else 300.0
    args = [
        "ffmpeg",
        "-i",
        str(path),
        "-vf",
        f"select='gt(scene,{threshold})',showinfo",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.Popen(
            args,
            stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            text=True,
        )
    except FileNotFoundError as exc:
        raise VidLensError(ErrorCode.FRAMES_FAILED, "找不到 ffmpeg 命令") from exc

    # 在后台线程中读取 stderr，防止管道满阻塞
    stderr_lines: list[str] = []

    def _read_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line)

    reader = threading.Thread(target=_read_stderr, daemon=True)
    reader.start()

    poll_interval = 0.2
    start = time.monotonic()

    while True:
        retcode = proc.poll()
        if retcode is not None:
            break
        elapsed = time.monotonic() - start
        if elapsed >= effective_timeout:
            proc.kill()
            proc.wait()
            raise VidLensError(ErrorCode.FRAMES_FAILED, "场景检测超时")
        if cancel is not None and cancel.cancelled:
            proc.kill()
            proc.wait()
            raise JobCancelled()
        time.sleep(poll_interval)

    reader.join(timeout=5.0)

    if retcode != 0:
        snippet = "".join(stderr_lines)[:300]
        raise VidLensError(
            ErrorCode.FRAMES_FAILED,
            f"场景检测失败（退出码 {retcode}）：{snippet}",
        )

    # showinfo 在 stderr 输出：pts_time:1.23456
    stderr_text = "".join(stderr_lines)
    times: list[float] = []
    for m in re.finditer(r"pts_time:([\d.]+)", stderr_text):
        try:
            times.append(float(m.group(1)))
        except ValueError:
            continue
    return sorted(times)


def grab_frame(
    path: Path,
    t: float,
    out_path: Path,
    max_edge: int = 1280,
    cancel: CancelToken | None = None,
) -> None:
    """在时刻 t（秒）截一帧 JPEG，长边不超过 max_edge，不放大小图。

    按长边判断缩放，横版（iw≥ih）限制宽度，竖版（ih>iw）限制高度。
    长边已不超过 max_edge 时保持原始尺寸（不放大）。
    支持可选取消（``cancel``）。
    """
    if cancel is not None:
        cancel.raise_if_cancelled()

    # gte(iw,ih) → 横版：宽为长边；否则 → 竖版：高为长边
    scale_expr = (
        f"scale=w='if(gte(iw,ih),min(iw,{max_edge}),-2)':h='if(gte(iw,ih),-2,min(ih,{max_edge}))'"
    )
    _run(
        [
            "ffmpeg",
            "-ss",
            str(t),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            scale_expr,
            "-q:v",
            "2",
            "-y",
            str(out_path),
        ],
        timeout=60.0,
    )
