from datetime import UTC, datetime
from pathlib import Path

import pytest

from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import JobCancelled
from vidlens.models import (
    LLM_PROVIDER_NAMES,
    CancelToken,
    Job,
    LlmProvider,
    Platform,
    VideoMeta,
    format_timestamp,
    timestamp_url,
)


def test_settings_defaults_when_env_empty() -> None:
    s = Settings.from_env({})
    assert s.data_dir == Path("data")
    assert s.jobs_dir == Path("data/jobs")
    assert s.port == 8765
    assert s.max_duration_s == 1800
    assert s.max_frames == 20
    assert s.keep_video is False
    assert s.whisper_model == "small"
    assert s.model == "claude-opus-5-5"
    assert s.effort == "medium"
    assert s.cookies_from_browser is None


def test_settings_read_from_env() -> None:
    s = Settings.from_env(
        {
            "VIDLENS_DATA_DIR": "/tmp/vl",
            "VIDLENS_MAX_FRAMES": "8",
            "VIDLENS_KEEP_VIDEO": "1",
            "VIDLENS_COOKIES_FROM_BROWSER": "chrome",
            "VIDLENS_MODEL": "  ",  # 空白视为未设置
        }
    )
    assert s.data_dir == Path("/tmp/vl")
    assert s.max_frames == 8
    assert s.keep_video is True
    assert s.cookies_from_browser == "chrome"
    assert s.model == "claude-opus-5-5"


def test_job_json_round_trip() -> None:
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    job = Job(
        id="20261218-120000-abc123",
        input="看看 https://youtu.be/abc",
        url="https://www.youtube.com/watch?v=abc",
        platform=Platform.YOUTUBE,
        meta=VideoMeta(url="https://www.youtube.com/watch?v=abc", platform=Platform.YOUTUBE),
        created_at=now,
        updated_at=now,
    )
    assert Job.model_validate_json(job.model_dump_json()) == job


def test_cancel_token() -> None:
    token = CancelToken()
    token.raise_if_cancelled()
    token.cancel()
    assert token.cancelled
    with pytest.raises(JobCancelled):
        token.raise_if_cancelled()


@pytest.mark.parametrize(
    ("seconds", "expected"), [(0, "00:00"), (83, "01:23"), (3725.9, "1:02:05"), (-3, "00:00")]
)
def test_format_timestamp(seconds: float, expected: str) -> None:
    assert format_timestamp(seconds) == expected


def test_timestamp_url_youtube_replaces_existing_t() -> None:
    meta = VideoMeta(url="https://www.youtube.com/watch?v=abc&t=5s", platform=Platform.YOUTUBE)
    assert timestamp_url(meta, 83.7) == "https://www.youtube.com/watch?v=abc&t=83s"


def test_timestamp_url_unsupported_platform() -> None:
    meta = VideoMeta(url="https://x.com/a/status/1", platform=Platform.X)
    assert timestamp_url(meta, 10) is None


def test_analysis_schema_produces_json_schema() -> None:
    schema = VideoAnalysis.model_json_schema()
    assert set(schema["required"]) >= {"video_type", "confidence", "recommendation"}


# ── add-local-upload 契约 ─────────────────────────────────────────────
def test_local_platform_contract() -> None:
    from vidlens.models import PLATFORM_NAMES, SUPPORTED_PLATFORMS

    assert Platform("local") is Platform.LOCAL
    assert PLATFORM_NAMES[Platform.LOCAL] == "本地文件"
    # 链接解析白名单不包含本地文件
    assert Platform.LOCAL not in SUPPORTED_PLATFORMS


def test_upload_error_codes() -> None:
    from vidlens.errors import ErrorCode

    for name in ("UNSUPPORTED_FILE", "FILE_TOO_LARGE", "INSUFFICIENT_STORAGE"):
        assert ErrorCode(name).value == name


def test_upload_settings() -> None:
    from vidlens.config import Settings

    assert Settings().max_upload_mb == 2048
    assert Settings.from_env({"VIDLENS_MAX_UPLOAD_MB": "10"}).max_upload_mb == 10
    assert Settings().uploads_dir == Settings().data_dir / "uploads"


# ── add-douyin 契约 ───────────────────────────────────────────────────
def test_douyin_platform_contract() -> None:
    from vidlens.models import PLATFORM_NAMES, SUPPORTED_PLATFORMS

    assert Platform("douyin") is Platform.DOUYIN
    assert PLATFORM_NAMES[Platform.DOUYIN] == "抖音"
    assert Platform.DOUYIN in SUPPORTED_PLATFORMS
    for p in (Platform.WEIXIN_CHANNELS, Platform.XIAOHONGSHU):
        assert p not in SUPPORTED_PLATFORMS


# ── add-bilibili 契约 ─────────────────────────────────────────────────
def test_bilibili_platform_contract() -> None:
    from vidlens.models import PLATFORM_NAMES, SUPPORTED_PLATFORMS

    assert Platform("bilibili") is Platform.BILIBILI
    assert PLATFORM_NAMES[Platform.BILIBILI] == "B 站"
    assert Platform.BILIBILI in SUPPORTED_PLATFORMS


# ── add-audio-upload 契约 ─────────────────────────────────────────────
def test_audio_only_contract() -> None:
    from vidlens.models import VideoMeta

    meta = VideoMeta(url="local:a.mp3", platform=Platform.LOCAL)
    assert meta.audio_only is False  # 老 meta.json 没有该字段时按视频处理
    old = VideoMeta.model_validate_json('{"url": "local:a.mp4", "platform": "local"}')
    assert old.audio_only is False
    assert VideoMeta(url="local:a.mp3", platform=Platform.LOCAL, audio_only=True).audio_only


def test_audio_duration_setting() -> None:
    from vidlens.config import Settings

    assert Settings().max_audio_duration_s == 7200
    assert Settings().max_duration_s == 1800  # 视频上限不变
    s = Settings.from_env({"VIDLENS_MAX_AUDIO_DURATION": "3600"})
    assert s.max_audio_duration_s == 3600


def test_llm_provider_settings_defaults() -> None:
    s = Settings.from_env({})
    assert s.llm_provider == LlmProvider.CODEX
    assert s.gemini_model == "gemini-3.8-flash"
    assert s.codex_model is None
    assert s.codex_effort == "medium"
    assert s.codex_bin is None
    assert s.codex_timeout_s == 900


def test_llm_provider_settings_from_env() -> None:
    s = Settings.from_env(
        {
            "VIDLENS_LLM_PROVIDER": " Gemini ",
            "VIDLENS_GEMINI_MODEL": "gemini-x",
            "VIDLENS_CODEX_MODEL": "gpt-y",
            "VIDLENS_CODEX_EFFORT": "high",
            "VIDLENS_CODEX_BIN": "/opt/codex",
            "VIDLENS_CODEX_TIMEOUT": "60",
        }
    )
    assert s.llm_provider == LlmProvider.GEMINI
    assert s.gemini_model == "gemini-x"
    assert s.codex_model == "gpt-y"
    assert s.codex_effort == "high"
    assert s.codex_bin == "/opt/codex"
    assert s.codex_timeout_s == 60


def test_llm_provider_invalid_value() -> None:
    """Scenario: 配置值非法 → 启动失败并列出可选值"""
    with pytest.raises(ValueError, match="codex、gemini、claude"):
        Settings.from_env({"VIDLENS_LLM_PROVIDER": "gpt"})


def test_llm_provider_names_cover_all() -> None:
    assert set(LLM_PROVIDER_NAMES) == set(LlmProvider)


def test_old_job_without_llm_provider() -> None:
    """Scenario: 老任务没有分析模型字段 → 读取为 None"""
    old = Job.model_validate_json(
        '{"id":"a","input":"x","url":"u","platform":"youtube",'
        '"created_at":"2026-12-18T12:00:00Z","updated_at":"2026-12-18T12:00:00Z"}'
    )
    assert old.llm_provider is None
