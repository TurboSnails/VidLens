"""运行配置：全部来自环境变量，均有默认值。

契约文件：只由 Orchestrator 修改，其他模块只读。
"""

from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

HOST = "127.0.0.1"  # 只监听本机，不可配置（见 design.md D1）


def _flag(value: str | None) -> bool:
    return value is not None and value.strip().lower() in {"1", "true", "yes", "on"}


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    data_dir: Path = Path("data")
    port: int = 8765
    max_duration_s: int = 1800
    max_frames: int = 20
    scene_threshold: float = 0.3
    keep_video: bool = False
    whisper_model: str = "small"
    model: str = "claude-opus-5-5"
    effort: str = "medium"
    cookies_from_browser: str | None = None
    max_upload_mb: int = 2048
    # 纯音频的时长上限（秒）；视频沿用 max_duration_s
    max_audio_duration_s: int = 7200

    @property
    def jobs_dir(self) -> Path:
        return self.data_dir / "jobs"

    @property
    def uploads_dir(self) -> Path:
        """上传暂存目录（接收中的 .part 文件）。"""
        return self.data_dir / "uploads"

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "Settings":
        """从环境变量构造；未设置的项使用默认值。"""
        values: dict[str, object] = {}
        mapping = {
            "VIDLENS_DATA_DIR": ("data_dir", Path),
            "VIDLENS_PORT": ("port", int),
            "VIDLENS_MAX_DURATION": ("max_duration_s", int),
            "VIDLENS_MAX_FRAMES": ("max_frames", int),
            "VIDLENS_SCENE_THRESHOLD": ("scene_threshold", float),
            "VIDLENS_WHISPER_MODEL": ("whisper_model", str),
            "VIDLENS_MODEL": ("model", str),
            "VIDLENS_EFFORT": ("effort", str),
            "VIDLENS_COOKIES_FROM_BROWSER": ("cookies_from_browser", str),
            "VIDLENS_MAX_UPLOAD_MB": ("max_upload_mb", int),
            "VIDLENS_MAX_AUDIO_DURATION": ("max_audio_duration_s", int),
        }
        for key, (field, convert) in mapping.items():
            raw = env.get(key)
            if raw is not None and raw.strip() != "":
                values[field] = convert(raw.strip())
        if "VIDLENS_KEEP_VIDEO" in env:
            values["keep_video"] = _flag(env.get("VIDLENS_KEEP_VIDEO"))
        return cls.model_validate(values)
