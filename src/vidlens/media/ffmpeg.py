"""ffmpeg/ffprobe 子进程薄封装。

失败抛 VidLensError（FRAMES_FAILED），带超时。
detect_scenes 和 grab_frame 支持可选取消（CancelToken）。
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.models import CancelToken

logger = logging.getLogger(__name__)

# 场景检测输出的灰度缩略图边长（像素），每张 THUMB_SIZE² 字节
THUMB_SIZE = 64

# 给每行输出标上级别，失败时据此只取错误行；-nostats 去掉进度刷新
_LOG_ARGS = ["-hide_banner", "-nostats", "-loglevel"]
_ERROR_LINE = re.compile(r"^(?:\[[^\]]* @ [^\]]*\] )*\[(?:error|fatal|panic)\] (.*\S)")
_MAX_REASON_LEN = 300
# 只认 showinfo 自己的行：视频标题等元数据里也可能出现 pts_time
_SCENE_TIME = re.compile(r"^\[Parsed_showinfo\S* @ [^\]]*\].*? pts_time:([\d.]+)", re.MULTILINE)


def failure_reason(stderr: str, *paths: Path) -> str:
    """从带级别标记的 ffmpeg 输出中提取失败原因，整理为一行。

    取首条错误（最接近根因）与末条错误（ffmpeg 的总结）。其他行可能带视频标题等
    元数据，一律不返回；``paths`` 所在目录的路径会被去掉，只留文件名。
    """
    # 不用 splitlines：它还会在 U+2028 等字符处断行，标题可借此伪造出错误行
    errors = [m.group(1) for line in stderr.split("\n") if (m := _ERROR_LINE.match(line))]
    if not errors:
        return "ffmpeg 未说明原因"
    reason = "；".join(dict.fromkeys((errors[0], errors[-1])))
    for path in paths:
        reason = reason.replace(f"{path.parent}{os.sep}", "")
    return reason[:_MAX_REASON_LEN]


def _run(
    args: list[str],
    *paths: Path,
    timeout: float = 120.0,
) -> subprocess.CompletedProcess[str]:
    """运行 ffmpeg；超时或非零退出时抛 VidLensError(FRAMES_FAILED)。

    ``paths`` 是命令用到的文件，失败说明中只保留它们的文件名。
    """
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        raise VidLensError(ErrorCode.FRAMES_FAILED, f"找不到命令：{args[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise VidLensError(ErrorCode.FRAMES_FAILED, "ffmpeg 执行超时") from exc
    if result.returncode != 0:
        raise VidLensError(
            ErrorCode.FRAMES_FAILED,
            f"ffmpeg 失败（退出码 {result.returncode}）：{failure_reason(result.stderr, *paths)}",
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


def _single_av_stream(path: Path) -> bool:
    """是否恰有一条视频流（封面图除外）且至多一条音轨；探测失败返回 False。

    只有这样，缩略图滤镜图的显式选流才必然与 ffmpeg 默认选流一致。
    """
    try:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "quiet",
                "-print_format",
                "json",
                "-show_entries",
                "stream=codec_type:stream_disposition=attached_pic",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
        streams = json.loads(result.stdout)["streams"]
        video = sum(
            s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
            for s in streams
        )
        audio = sum(s.get("codec_type") == "audio" for s in streams)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError, AttributeError):
        return False
    return result.returncode == 0 and video == 1 and audio <= 1


class SceneTimeoutError(VidLensError):
    """场景检测超过总时限（与其他检测失败区分，超时后不再重试）。"""


def detect_scenes(
    path: Path,
    threshold: float,
    cancel: CancelToken | None = None,
    timeout: float | None = None,
    thumbs_path: Path | None = None,
) -> list[float]:
    """用 ffmpeg 场景切换滤镜检测切换时间点（秒）。

    使用 ``select='gt(scene,T)',showinfo`` 解析 stderr 中的 pts_time。
    支持取消（``cancel``）和超时（``timeout``）：触发时 kill 子进程。
    取消抛 ``JobCancelled``；超时抛 ``VidLensError(FRAMES_FAILED)``。

    给出 ``thumbs_path`` 时，同一进程按切换点顺序写入灰度缩略图
    （裸数据，每张 ``THUMB_SIZE``×``THUMB_SIZE`` 字节）。多视频流或多音轨的文件
    不输出缩略图。切换时间与是否输出缩略图无关。
    """
    effective_timeout = timeout if timeout is not None else 300.0
    select = f"select='gt(scene,{threshold})',showinfo"
    # showinfo 以 info 级别输出切换时间，不能调低
    args = ["ffmpeg", *_LOG_ARGS, "level+info", "-nostdin", "-i", str(path)]
    if thumbs_path is not None and _single_av_stream(path):
        # 音轨必须留在第一个输出里：TS 等格式按所用流中最早的起始时间归零，
        # 丢掉音轨（如 -an）会使 pts_time 偏移。用 split 只做一次场景检测。
        # 缩略图一路重排为每 1000 秒一帧，避免时长较长的末帧被复制；帧时长超过
        # 约 1100 秒或中途改变分辨率时数量仍会对不上，由调用方的大小检查拦下。
        # 不用 -fps_mode，以兼容旧版 ffmpeg。
        graph = (
            f"[0:V:0]{select},split[cuts][small];"
            f"[small]settb=1,setpts=N*1000/TB,"
            f"scale={THUMB_SIZE}:{THUMB_SIZE}:flags=area,format=gray[thumbs]"
        )
        args += ["-filter_complex", graph]
        args += ["-map", "[cuts]", "-map", "0:a?", "-f", "null", "-"]
        args += ["-map", "[thumbs]", "-r", "1/1000", "-f", "rawvideo", "-y", str(thumbs_path)]
    else:
        args += ["-vf", select, "-f", "null", "-"]
    try:
        proc = subprocess.Popen(
            args,
            stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            text=True,
            errors="replace",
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

    try:
        while True:
            retcode = proc.poll()
            if retcode is not None:
                break
            elapsed = time.monotonic() - start
            if elapsed >= effective_timeout:
                raise SceneTimeoutError(ErrorCode.FRAMES_FAILED, "场景检测超时")
            if cancel is not None and cancel.cancelled:
                raise JobCancelled()
            time.sleep(poll_interval)
    finally:
        # 任何退出路径都不留下仍在写缩略图的子进程
        if proc.poll() is None:
            proc.kill()
            proc.wait()

    reader.join(timeout=5.0)

    if retcode != 0:
        paths = (path,) if thumbs_path is None else (path, thumbs_path)
        reason = failure_reason("".join(stderr_lines), *paths)
        raise VidLensError(
            ErrorCode.FRAMES_FAILED,
            f"场景检测失败（退出码 {retcode}）：{reason}",
        )

    # showinfo 在 stderr 输出：pts_time:1.23456
    stderr_text = "".join(stderr_lines)
    times: list[float] = []
    for m in _SCENE_TIME.finditer(stderr_text):
        try:
            times.append(float(m.group(1)))
        except ValueError:
            continue
    if thumbs_path is not None and times != sorted(times):
        # 时间戳乱序时缩略图顺序无法与排序后的时间对应，丢弃缩略图
        try:
            thumbs_path.unlink(missing_ok=True)
        except OSError:
            logger.warning("无法删除乱序的缩略图")
            with contextlib.suppress(OSError):
                thumbs_path.write_bytes(b"")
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
            *_LOG_ARGS,
            "level+error",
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
        path,
        out_path,
        timeout=60.0,
    )
