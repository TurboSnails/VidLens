"""运行配置：全部来自环境变量，均有默认值。

契约文件：只由 Orchestrator 修改，其他模块只读。
"""

from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from vidlens.models import LlmProvider

HOST = "127.0.0.1"  # 只监听本机，不可配置（见 design.md D1）


def _flag(value: str | None) -> bool:
    return value is not None and value.strip().lower() in {"1", "true", "yes", "on"}


def _llm_provider(value: str) -> LlmProvider:
    try:
        return LlmProvider(value.lower())
    except ValueError:
        choices = "、".join(p.value for p in LlmProvider)
        raise ValueError(f"VIDLENS_LLM_PROVIDER 只能是 {choices} 之一，当前为 {value!r}") from None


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
    # AI 分析：默认模型来源（任务可单独指定）
    llm_provider: LlmProvider = LlmProvider.CODEX
    gemini_model: str = "gemini-3.8-flash"
    codex_model: str | None = None  # None 时用 Codex 自己的默认模型
    codex_effort: str = "medium"
    codex_bin: str | None = None  # None 时从 PATH 查找 codex
    codex_timeout_s: int = 900
    # 远程访问（经 Tailscale Serve）：保留原始字符串，由 api/remote.resolve_remote 校验；
    # 配置有误时只关闭远程端口，不影响本机服务启动
    remote_port: str | None = None  # 默认 8775
    remote_host: str | None = None  # 这台 Mac 的 Tailscale HTTPS 域名
    remote_users: str | None = None  # 允许访问的 Tailscale 账号，逗号分隔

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
        mapping: dict[str, tuple[str, Callable[[str], object]]] = {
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
            "VIDLENS_LLM_PROVIDER": ("llm_provider", _llm_provider),
            "VIDLENS_GEMINI_MODEL": ("gemini_model", str),
            "VIDLENS_CODEX_MODEL": ("codex_model", str),
            "VIDLENS_CODEX_EFFORT": ("codex_effort", str),
            "VIDLENS_CODEX_BIN": ("codex_bin", str),
            "VIDLENS_CODEX_TIMEOUT": ("codex_timeout_s", int),
            "VIDLENS_REMOTE_PORT": ("remote_port", str),
            "VIDLENS_REMOTE_HOST": ("remote_host", str),
            "VIDLENS_REMOTE_USERS": ("remote_users", str),
        }
        for key, (field, convert) in mapping.items():
            raw = env.get(key)
            if raw is not None and raw.strip() != "":
                values[field] = convert(raw.strip())
        if "VIDLENS_KEEP_VIDEO" in env:
            values["keep_video"] = _flag(env.get("VIDLENS_KEEP_VIDEO"))
        return cls.model_validate(values)
