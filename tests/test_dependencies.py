"""依赖兼容性回归测试：在不下载模型的前提下覆盖第三方库之间的真实调用路径。"""

import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="需要 ffmpeg")
def test_faster_whisper_can_decode_audio_with_installed_pyav(tmp_path: Path) -> None:
    """faster-whisper 1.2.x 调用 av.open(metadata_errors=...)，PyAV 19 起移除了该参数。

    语音识别路径在转写前必经此解码；单元测试用假模型覆盖不到，这里用真实音频兜底。
    """
    from faster_whisper import decode_audio

    wav = tmp_path / "silence.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=16000:cl=mono",
            "-t",
            "1",
            str(wav),
        ],
        check=True,
        timeout=30,
    )
    audio = decode_audio(str(wav))
    assert len(audio) == pytest.approx(16000, rel=0.05)
