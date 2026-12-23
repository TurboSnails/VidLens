"""ffmpeg 失败时给出真正原因，且不带版本信息、视频元数据与目录路径（使用真实 ffmpeg）。"""

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.media import ffmpeg, keyframes
from vidlens.media.ffmpeg import detect_scenes, grab_frame
from vidlens.media.keyframes import FfmpegFrameExtractor
from vidlens.models import CancelToken

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")

TITLE = "SECRET-TITLE"


@pytest.fixture
def broken(tmp_path: Path) -> Path:
    path = tmp_path / "broken.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 500)
    return path


@pytest.fixture
def titled(tmp_path: Path) -> Path:
    path = tmp_path / "titled.mp4"
    source = ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *source, "-metadata", f"title={TITLE}", str(path)],
        check=True,
    )
    return path


def _assert_clean(message: str, tmp_path: Path) -> None:
    assert "\n" not in message
    assert "ffmpeg version" not in message
    assert "configuration:" not in message
    assert TITLE not in message
    assert str(tmp_path) not in message


def test_detect_scenes_reports_cause(broken: Path, tmp_path: Path) -> None:
    with pytest.raises(VidLensError) as info:
        detect_scenes(broken, 0.3)
    assert info.value.code == ErrorCode.FRAMES_FAILED
    assert "moov atom not found" in info.value.message
    _assert_clean(info.value.message, tmp_path)


def test_grab_frame_reports_cause(broken: Path, tmp_path: Path) -> None:
    with pytest.raises(VidLensError) as info:
        grab_frame(broken, 0.0, tmp_path / "x.jpg")
    assert info.value.code == ErrorCode.FRAMES_FAILED
    assert "moov atom not found" in info.value.message
    _assert_clean(info.value.message, tmp_path)


# 输出目录与视频目录无关：缩略图实际写在系统临时目录
def test_grab_failure_does_not_leak_title_or_output_dir(
    titled: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    out_dir = tmp_path_factory.mktemp("elsewhere") / "missing"
    with pytest.raises(VidLensError) as info:
        grab_frame(titled, 0.0, out_dir / "x.jpg")
    assert "x.jpg" in info.value.message
    assert str(out_dir) not in info.value.message
    _assert_clean(info.value.message, tmp_path)


def test_scene_failure_does_not_leak_title_or_output_dir(
    titled: Path, tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    out_dir = tmp_path_factory.mktemp("elsewhere") / "missing"
    with pytest.raises(VidLensError) as info:
        detect_scenes(titled, 0.3, thumbs_path=out_dir / "thumbs.raw")
    assert "No such file or directory" in info.value.message
    assert str(out_dir) not in info.value.message
    _assert_clean(info.value.message, tmp_path)


def test_metadata_is_not_parsed_as_scene_time(tmp_path: Path) -> None:
    path = tmp_path / "video.mkv"
    source = ["-f", "lavfi", "-i", "testsrc=size=64x64:rate=5:duration=1"]
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", *source, "-metadata", "title=x pts_time:77.5", str(path)],
        check=True,
    )
    assert detect_scenes(path, 0.99) == []


def test_non_utf8_output_is_tolerated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "ffmpeg"
    fake.write_bytes(
        b"#!/bin/sh\nprintf '[info] title: \\377\\376\\n[error] real cause\\n' >&2\nexit 1\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    with pytest.raises(VidLensError, match="real cause"):
        detect_scenes(tmp_path / "v.mp4", 0.3)
    with pytest.raises(VidLensError, match="real cause"):
        grab_frame(tmp_path / "v.mp4", 0.0, tmp_path / "x.jpg")


def test_timeout_message_has_no_command_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def expire(args: list[str], **_: object) -> None:
        raise subprocess.TimeoutExpired(args, 60)

    monkeypatch.setattr(subprocess, "run", expire)
    with pytest.raises(VidLensError) as info:
        grab_frame(tmp_path / "v.mp4", 0.0, tmp_path / "x.jpg")
    assert info.value.message == "ffmpeg 执行超时"


def test_failure_reason_keeps_first_and_last_error() -> None:
    noise = "".join(f"[h264 @ 0x{i:x}] [error] bad slice {i}\n" for i in range(500))
    stderr = (
        "    title           : [error] 标题\n"
        "[mov @ 0x1] [warning] only a warning\n"
        "[mov @ 0x1] [error] root cause\n" + noise + "[fatal] final summary\n"
    )
    assert ffmpeg.failure_reason(stderr) == "root cause；final summary"


def test_failure_reason_accepts_nested_prefixes() -> None:
    assert ffmpeg.failure_reason("[a#0 @ 0x1] [b @ 0x2] [error] cause\n") == "cause"


@pytest.mark.parametrize("sep", ["\u2028", "\x85"])
def test_failure_reason_only_splits_on_newlines(sep: str) -> None:
    """标题里的特殊换行符不得伪造出错误行。"""
    stderr = f"[info]     title : x{sep}[error] {TITLE}\n[error] cause\n"
    assert ffmpeg.failure_reason(stderr) == "cause"


def test_failure_reason_deduplicates_and_limits_length() -> None:
    assert ffmpeg.failure_reason("[error] same\n[error] same\n") == "same"
    assert len(ffmpeg.failure_reason(f"[error] {'长' * 5000}\n")) <= 300


@pytest.mark.parametrize("stderr", ["", "Input #0, mov\n    title : 标题\n"])
def test_failure_reason_without_error_lines_never_echoes_output(stderr: str) -> None:
    assert ffmpeg.failure_reason(stderr) == "ffmpeg 未说明原因"


def test_all_grabs_failed_includes_cause(broken: Path, tmp_path: Path) -> None:
    out = tmp_path / "frames"
    out.mkdir()
    extractor = FfmpegFrameExtractor(Settings(data_dir=tmp_path))
    with pytest.raises(VidLensError) as info:
        extractor.extract(broken, out, 10.0, lambda *_: None, CancelToken())
    assert info.value.code == ErrorCode.FRAMES_FAILED
    assert info.value.message.startswith("所有帧截图均失败，无法提取关键帧")
    assert "moov atom not found" in info.value.message
    _assert_clean(info.value.message, tmp_path)


def _write_nothing(*_: object, **__: object) -> None:
    """正常返回但不生成文件。"""


def _disk_full(*_: object, **__: object) -> None:
    raise OSError(28, "No space left on device", "/private/dir/x.jpg")


@pytest.mark.parametrize(
    ("grab", "reason"),
    [(_write_nothing, "ffmpeg 未生成截图"), (_disk_full, "No space left on device")],
)
def test_all_grabs_failed_other_causes(
    grab: Callable[..., None],
    reason: str,
    broken: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(keyframes, "grab_frame", grab)
    extractor = FfmpegFrameExtractor(Settings(data_dir=tmp_path))
    with pytest.raises(VidLensError) as info:
        extractor.extract(broken, tmp_path / "frames", 10.0, lambda *_: None, CancelToken())
    assert info.value.message == f"所有帧截图均失败，无法提取关键帧：{reason}"
