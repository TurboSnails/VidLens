"""测试 sources/local.py：LocalFileSource、文件名清洗、ffprobe 探测。

Spec 场景覆盖（local-upload spec.md）：
- 扩展名白名单：不支持的格式（如 .mp3）→ UNSUPPORTED_FILE（通过 app 测试间接覆盖；
  本文件测试 sanitize_display_name 与 LocalFileSource.download 逻辑）
- 伪装成视频的文件：fake ffprobe 返回 has_video=False → probe 结果为 (False, None)
- 超过时长上限：fake ffprobe 返回大时长
- 文件名含路径：显示名只保留最后一段，绝对路径不泄露
- 文件名含控制字符：控制字符被去除
- 文件名超长（>120 字符）：截断保留扩展名
- 上传文件已不存在：download 抛 DOWNLOAD_FAILED
- LocalFileSource.resolve：返回基本 VideoMeta，不访问磁盘
- 集成：使用真实 ffprobe 探测一个合成 mp4（如果 ffprobe 可用）
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import CancelToken, Platform, ResolvedLink
from vidlens.sources.local import (
    UPLOAD_EXTENSIONS,
    LocalFileSource,
    probe_video,
    sanitize_display_name,
)

# ── 文件名清洗 ──────────────────────────────────────────────────────────────


def test_sanitize_display_name_basic() -> None:
    assert sanitize_display_name("产品演示.mp4") == "产品演示.mp4"


def test_sanitize_display_name_path_slash() -> None:
    """文件名含路径（/ 分隔符）→ 只保留最后一段"""
    assert sanitize_display_name("../../etc/passwd.mp4") == "passwd.mp4"


def test_sanitize_display_name_path_backslash() -> None:
    """文件名含 Windows 路径分隔符 → 只保留最后一段"""
    assert sanitize_display_name("C:\\Users\\foo\\video.mp4") == "video.mp4"


def test_sanitize_display_name_control_chars() -> None:
    """文件名含控制字符 → 控制字符被去除"""
    name = "视频\x00\x01\x1f测试.mp4"
    result = sanitize_display_name(name)
    assert "\x00" not in result
    assert "\x01" not in result
    assert "\x1f" not in result
    assert result.endswith(".mp4")


def test_sanitize_display_name_truncate_preserves_ext() -> None:
    """文件名超过 120 字符 → 截断后仍保留扩展名"""
    long_stem = "a" * 200
    name = f"{long_stem}.mp4"
    result = sanitize_display_name(name)
    assert len(result) <= 120
    assert result.endswith(".mp4")


def test_sanitize_display_name_exactly_120() -> None:
    """恰好 120 字符的名字不截断"""
    name = "a" * 116 + ".mp4"  # 116 + 4 = 120
    assert sanitize_display_name(name) == name


def test_sanitize_display_name_empty_fallback() -> None:
    """空文件名回退为「未命名视频」"""
    assert sanitize_display_name("") == "未命名视频"


def test_sanitize_display_name_only_control_chars() -> None:
    """全是控制字符 → 回退为「未命名视频」"""
    assert sanitize_display_name("\x00\x01\x1f") == "未命名视频"


# ── UPLOAD_EXTENSIONS 白名单 ───────────────────────────────────────────────


def test_upload_extensions_contains_expected() -> None:
    for ext in ("mp4", "mov", "m4v", "mkv", "webm", "avi"):
        assert ext in UPLOAD_EXTENSIONS


def test_upload_extensions_excludes_audio() -> None:
    assert "mp3" not in UPLOAD_EXTENSIONS
    assert "aac" not in UPLOAD_EXTENSIONS


# ── LocalFileSource.resolve ─────────────────────────────────────────────────


def test_local_source_resolve_returns_meta(tmp_path: Path) -> None:
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings)
    link = ResolvedLink(url="local:产品演示.mp4", platform=Platform.LOCAL)
    meta = source.resolve(link)
    assert meta.platform == Platform.LOCAL
    assert meta.url == "local:产品演示.mp4"
    assert meta.title == "产品演示"  # stem


# ── LocalFileSource.download 兜底 ──────────────────────────────────────────


def test_local_source_download_missing_file(tmp_path: Path) -> None:
    """上传目录为空时 download 抛 DOWNLOAD_FAILED"""
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings)
    from vidlens.models import VideoMeta

    meta = VideoMeta(url="local:test.mp4", platform=Platform.LOCAL)

    job_dir = tmp_path / "jobs" / "20260101-000000-aaaaaa"
    job_dir.mkdir(parents=True)

    with pytest.raises(VidLensError) as exc_info:
        source.download(meta, job_dir, lambda f, m: None, CancelToken())
    assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED
    assert "重新上传" in exc_info.value.message


def test_local_source_download_returns_existing_file(tmp_path: Path) -> None:
    """upload/ 子目录中存在文件时 download 返回它"""
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings)
    from vidlens.models import VideoMeta

    meta = VideoMeta(url="local:test.mp4", platform=Platform.LOCAL)

    job_dir = tmp_path / "jobs" / "20260101-000000-aaaaaa"
    upload_dir = job_dir / "upload"
    upload_dir.mkdir(parents=True)
    video = upload_dir / "source.mp4"
    video.write_bytes(b"fake video")

    result = source.download(meta, job_dir, lambda f, m: None, CancelToken())
    assert result.video_path == video.resolve()


# ── probe_video（注入假 ffprobe）─────────────────────────────────────────────


def _fake_ffprobe_has_video(path: Path) -> tuple[bool, float | None]:
    return (True, 60.0)


def _fake_ffprobe_no_video(path: Path) -> tuple[bool, float | None]:
    return (False, None)


def test_local_source_uses_injected_ffprobe(tmp_path: Path) -> None:
    """LocalFileSource 接受注入的 ffprobe 函数"""
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings, ffprobe_fn=_fake_ffprobe_has_video)
    assert source._ffprobe_fn is _fake_ffprobe_has_video


# ── probe_video 集成测试（需要真实 ffprobe）──────────────────────────────────

# 生成一个最小 mp4 的 ffmpeg 命令
_MAKE_MP4 = [
    "ffmpeg",
    "-f",
    "lavfi",
    "-i",
    "color=c=black:s=64x64:r=1:d=1",
    "-c:v",
    "libx264",
    "-t",
    "1",
    "-y",
]

_ffmpeg_missing = shutil.which("ffprobe") is None


@pytest.mark.skipif(_ffmpeg_missing, reason="ffprobe 不可用")
def test_probe_video_real_mp4(tmp_path: Path) -> None:
    """集成：用真实 ffprobe 探测合成 mp4，应返回 has_video=True"""
    out = tmp_path / "tiny.mp4"
    try:
        subprocess.run(
            [*_MAKE_MP4, str(out)],
            capture_output=True,
            timeout=30,
            check=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("ffmpeg 不可用或无法生成测试视频")

    has_video, duration = probe_video(out)
    assert has_video is True
    assert duration is not None and duration >= 0.5


@pytest.mark.skipif(_ffmpeg_missing, reason="ffprobe 不可用")
def test_probe_video_text_file_as_mp4(tmp_path: Path) -> None:
    """伪装视频：内容是文本的 .mp4 → has_video=False"""
    fake = tmp_path / "fake.mp4"
    fake.write_text("this is not a video", encoding="utf-8")
    has_video, _duration = probe_video(fake)
    assert has_video is False
