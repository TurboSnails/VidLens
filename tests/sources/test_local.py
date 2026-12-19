"""测试 sources/local.py：LocalFileSource、文件名清洗、ffprobe 探测。

Spec 场景覆盖（local-upload spec.md）：
- 扩展名白名单：视频 + 音频格式（add-audio-upload）
- probe_media：按 ffprobe 输出判断视频 / 音频，专辑封面（attached_pic）不算视频
- 文件名含路径：显示名只保留最后一段，绝对路径不泄露
- 文件名含控制字符：控制字符被去除
- 文件名超长（>120 字符）：截断保留扩展名
- 上传文件已不存在：download 抛 DOWNLOAD_FAILED
- LocalFileSource.resolve：返回基本 VideoMeta，不访问磁盘
- 集成：使用真实 ffprobe 探测一个合成 mp4（如果 ffprobe 可用）
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import CancelToken, Platform, ResolvedLink, VideoMeta
from vidlens.sources.local import (
    AUDIO_EXTENSIONS,
    UPLOAD_EXTENSIONS,
    VIDEO_EXTENSIONS,
    LocalFileSource,
    MediaProbe,
    probe_media,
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


def test_upload_extensions_excludes_other_formats() -> None:
    for ext in ("docx", "txt", "jpg", "amr", "silk"):
        assert ext not in UPLOAD_EXTENSIONS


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


# ── probe_media（注入假 subprocess.run）──────────────────────────────────────


def _fake_run(stdout: str, returncode: int = 0) -> Callable[..., subprocess.CompletedProcess[str]]:
    def _run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, returncode, stdout=stdout, stderr="")

    return _run


def _streams_json(*streams: dict[str, object], duration: str | None = "12.5") -> str:
    fmt: dict[str, object] = {"duration": duration} if duration is not None else {}
    return json.dumps({"streams": list(streams), "format": fmt})


_VIDEO = {"codec_type": "video", "codec_name": "h264", "disposition": {"attached_pic": 0}}
_COVER = {"codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}}
_AUDIO = {"codec_type": "audio", "codec_name": "mp3"}


@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        ((_VIDEO, _AUDIO), MediaProbe(has_video=True, has_audio=True, duration_s=12.5)),
        ((_VIDEO,), MediaProbe(has_video=True, has_audio=False, duration_s=12.5)),
        ((_AUDIO,), MediaProbe(has_video=False, has_audio=True, duration_s=12.5)),
        # 专辑封面（attached_pic）不算视频
        ((_COVER, _AUDIO), MediaProbe(has_video=False, has_audio=True, duration_s=12.5)),
        ((), MediaProbe(has_video=False, has_audio=False, duration_s=12.5)),
    ],
)
def test_probe_media_classifies_streams(
    monkeypatch: pytest.MonkeyPatch,
    streams: tuple[dict[str, object], ...],
    expected: MediaProbe,
) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(_streams_json(*streams)))
    assert probe_media(Path("x")) == expected


def test_probe_media_missing_duration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(_streams_json(_AUDIO, duration=None)))
    assert probe_media(Path("x")) == MediaProbe(has_video=False, has_audio=True, duration_s=None)


@pytest.mark.parametrize(("stdout", "rc"), [("not json", 0), ("{}", 1), ("[]", 0)])
def test_probe_media_bad_output(monkeypatch: pytest.MonkeyPatch, stdout: str, rc: int) -> None:
    monkeypatch.setattr(subprocess, "run", _fake_run(stdout, rc))
    assert probe_media(Path("x")) == MediaProbe(has_video=False, has_audio=False, duration_s=None)


def test_probe_media_ffprobe_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    def _missing(*args: object, **kwargs: object) -> None:
        raise FileNotFoundError("ffprobe")

    monkeypatch.setattr(subprocess, "run", _missing)
    assert probe_media(Path("x")) == MediaProbe(has_video=False, has_audio=False, duration_s=None)


def test_upload_extensions() -> None:
    assert {"mp4", "mov", "m4v", "mkv", "webm", "avi"} == VIDEO_EXTENSIONS
    assert {"mp3", "m4a", "wav", "aac", "flac", "ogg", "opus"} == AUDIO_EXTENSIONS
    assert UPLOAD_EXTENSIONS == VIDEO_EXTENSIONS | AUDIO_EXTENSIONS


def _fake_probe(path: Path) -> MediaProbe:
    return MediaProbe(has_video=True, has_audio=True, duration_s=60.0)


def test_local_source_uses_injected_ffprobe(tmp_path: Path) -> None:
    """LocalFileSource 接受注入的探测函数"""
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings, ffprobe_fn=_fake_probe)
    assert source._ffprobe_fn is _fake_probe


def test_download_finds_uploaded_audio(tmp_path: Path) -> None:
    """兜底路径：upload/ 下的音频文件同样能被找到"""
    settings = Settings(data_dir=tmp_path)
    source = LocalFileSource(settings)
    meta = VideoMeta(url="local:播客.mp3", platform=Platform.LOCAL, audio_only=True)
    upload_dir = tmp_path / "job" / "upload"
    upload_dir.mkdir(parents=True)
    audio = upload_dir / "source.mp3"
    audio.write_bytes(b"fake audio")
    result = source.download(meta, tmp_path / "job", lambda f, m: None, CancelToken())
    assert result.video_path == audio.resolve()


# ── probe_media 集成测试（需要真实 ffmpeg / ffprobe）─────────────────────────

_ffmpeg_missing = shutil.which("ffprobe") is None or shutil.which("ffmpeg") is None


def _ffmpeg(*args: str) -> None:
    try:
        subprocess.run(
            ["ffmpeg", "-v", "error", "-y", *args], capture_output=True, timeout=30, check=True
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        pytest.skip("ffmpeg 无法生成测试文件")


@pytest.mark.skipif(_ffmpeg_missing, reason="ffmpeg 不可用")
def test_probe_media_real_files(tmp_path: Path) -> None:
    """集成：真实 mp4 / mp3 / 带封面 mp3 / 只有音轨的 mp4 / 伪装 mp3"""
    mp4 = tmp_path / "tiny.mp4"
    _ffmpeg(
        "-f", "lavfi", "-i", "color=c=black:s=64x64:r=1:d=1", "-c:v", "libx264", "-t", "1", str(mp4)
    )
    mp3 = tmp_path / "tone.mp3"
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "libmp3lame", str(mp3))
    cover_png = tmp_path / "cover.png"
    _ffmpeg("-f", "lavfi", "-i", "color=c=red:s=64x64:d=1", "-frames:v", "1", str(cover_png))
    cover_mp3 = tmp_path / "cover.mp3"
    _ffmpeg(
        "-i",
        str(mp3),
        "-i",
        str(cover_png),
        "-map",
        "0",
        "-map",
        "1",
        "-c:a",
        "copy",
        "-c:v",
        "mjpeg",
        "-disposition:v",
        "attached_pic",
        str(cover_mp3),
    )
    audio_mp4 = tmp_path / "audio_only.mp4"
    _ffmpeg("-f", "lavfi", "-i", "sine=f=440:d=2", "-c:a", "aac", str(audio_mp4))
    fake_mp3 = tmp_path / "fake.mp3"
    fake_mp3.write_text("this is not audio", encoding="utf-8")

    v = probe_media(mp4)
    assert v.has_video and v.duration_s is not None and v.duration_s >= 0.5
    a = probe_media(mp3)
    assert (a.has_video, a.has_audio) == (False, True)
    assert a.duration_s is not None and 1.5 <= a.duration_s <= 2.5
    c = probe_media(cover_mp3)
    assert (c.has_video, c.has_audio) == (False, True), "封面图不应算作视频"
    o = probe_media(audio_mp4)
    assert (o.has_video, o.has_audio) == (False, True)
    f = probe_media(fake_mp3)
    assert (f.has_video, f.has_audio) == (False, False)
