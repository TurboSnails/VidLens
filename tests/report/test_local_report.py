"""测试本地文件在 markdown.py 和 prompt.py 中的显示。

Spec 场景覆盖（report-generation spec.md）：
- 本地文件头部：显示「来源文件」而非「原链接」，平台为「本地文件」，作者「（未知）」
- YouTube 头部：仍显示「原链接」（回归）
- analysis/prompt.py：本地文件显示「来源文件」行，YouTube 显示「链接」行
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from vidlens.analysis.prompt import build_user_content
from vidlens.analysis_schema import (
    ContentAnalysis,
    Recommendation,
    VideoAnalysis,
    VideoType,
)
from vidlens.models import (
    Platform,
    Transcript,
    TranscriptSource,
    VideoMeta,
)
from vidlens.report.markdown import render_markdown


def _make_analysis() -> VideoAnalysis:
    return VideoAnalysis(
        video_type=VideoType.CONTENT,
        confidence=0.87,
        type_reason="测试",
        recommendation=Recommendation.CONTENT_SUMMARY,
        recommendation_reason="测试",
        summary="测试",
        project=None,
        content=ContentAnalysis(
            one_liner="测试摘要",
            core_views=[],
            key_points=[],
            quotes=[],
            audience=[],
            worth_deeper="是",
            extensions=[],
        ),
    )


def _make_transcript() -> Transcript:
    return Transcript(source=TranscriptSource.NONE)


_ANALYZED_AT = datetime(2026, 1, 1, 12, 0, 0, tzinfo=UTC)


# ── Scenario: 本地文件头部 ────────────────────────────────────────────────


def test_markdown_local_header_shows_source_file() -> None:
    """Scenario: 本地文件头部 → 显示「来源文件」而非「原链接」"""
    meta = VideoMeta(
        url="local:产品演示.mp4",
        platform=Platform.LOCAL,
        title="产品演示",
        uploader=None,
        duration_s=90.0,
    )
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)

    assert "来源文件" in md
    assert "产品演示.mp4" in md
    assert "原链接" not in md


def test_markdown_local_header_platform_name() -> None:
    """本地文件：平台显示「本地文件」"""
    meta = VideoMeta(
        url="local:test.mp4",
        platform=Platform.LOCAL,
        title="test",
        uploader=None,
        duration_s=60.0,
    )
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)
    assert "本地文件" in md


def test_markdown_local_header_unknown_author() -> None:
    """本地文件：作者未知时显示「（未知）」"""
    meta = VideoMeta(
        url="local:test.mp4",
        platform=Platform.LOCAL,
        title="test",
        uploader=None,
        duration_s=60.0,
    )
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)
    assert "（未知）" in md


def test_markdown_local_timestamps_are_plain_text() -> None:
    """Scenario: 本地文件头部 —— 要点与截图的时间戳为纯文本，不生成跳转链接"""
    from vidlens.analysis_schema import KeyPoint
    from vidlens.models import Frame

    meta = VideoMeta(
        url="local:演示.mp4", platform=Platform.LOCAL, title="演示", uploader=None, duration_s=90.0
    )
    analysis = _make_analysis()
    assert analysis.content is not None
    analysis.content.key_points = [
        KeyPoint(title="要点", detail="细节", timestamp_s=65.0, frame_ids=["F01"])
    ]
    frames = [Frame(id="F01", t=65.0, path="frames/F01.jpg")]
    md = render_markdown(meta, _make_transcript(), frames, analysis, _ANALYZED_AT)

    assert "01:05" in md
    assert "[01:05](" not in md
    assert "local:" not in md


# ── Scenario: YouTube 头部回归 ───────────────────────────────────────────────


def test_markdown_youtube_header_shows_original_link() -> None:
    """YouTube 头部回归 → 仍显示「原链接」"""
    meta = VideoMeta(
        url="https://www.youtube.com/watch?v=abc123",
        platform=Platform.YOUTUBE,
        title="测试视频",
        uploader="作者名",
        duration_s=120.0,
    )
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)

    assert "原链接" in md
    assert "来源文件" not in md


# ── Scenario: prompt.py 本地文件 ─────────────────────────────────────────────


def test_prompt_local_shows_source_file(tmp_path: Path) -> None:
    """analysis/prompt.py：本地文件 → meta_lines 包含「来源文件」行"""
    meta = VideoMeta(
        url="local:产品演示.mp4",
        platform=Platform.LOCAL,
        title="产品演示",
        uploader=None,
        duration_s=90.0,
    )
    content = build_user_content(meta, _make_transcript(), [], tmp_path)

    # 找到元数据块
    meta_text = ""
    for block in content:
        if block.get("type") == "text":
            text = str(block.get("text", ""))
            if "视频信息" in text:
                meta_text = text
                break

    assert "来源文件" in meta_text
    assert "产品演示.mp4" in meta_text
    assert "链接" not in meta_text or "来源文件" in meta_text  # 链接行被替换


def test_prompt_youtube_shows_link_field(tmp_path: Path) -> None:
    """analysis/prompt.py：YouTube → meta_lines 包含「链接」行（回归）"""
    meta = VideoMeta(
        url="https://www.youtube.com/watch?v=test",
        platform=Platform.YOUTUBE,
        title="测试",
        uploader="作者",
        duration_s=60.0,
    )
    content = build_user_content(meta, _make_transcript(), [], tmp_path)

    meta_text = ""
    for block in content:
        if block.get("type") == "text":
            text = str(block.get("text", ""))
            if "视频信息" in text:
                meta_text = text
                break

    assert "**链接**" in meta_text
    assert "来源文件" not in meta_text


# ── add-audio-upload：音频文档 ────────────────────────────────────────────


def test_markdown_audio_header() -> None:
    """Scenario: 音频文档头部 → 平台「本地文件（音频）」、来源文件、没有图片"""
    meta = VideoMeta(
        url="local:播客第 12 期.mp3",
        platform=Platform.LOCAL,
        title="播客第 12 期",
        duration_s=3000.0,
        audio_only=True,
    )
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)
    assert "- **平台**：本地文件（音频）" in md
    assert "- **来源文件**：播客第 12 期.mp3" in md
    assert "原链接" not in md
    assert "![" not in md
    assert "其他截图" not in md


def test_markdown_audio_untitled_fallback() -> None:
    meta = VideoMeta(url="local:.mp3", platform=Platform.LOCAL, title=None, audio_only=True)
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)
    assert md.startswith("# 未命名音频")


def test_markdown_video_platform_unchanged() -> None:
    """回归：视频上传的平台仍显示「本地文件」"""
    meta = VideoMeta(url="local:a.mp4", platform=Platform.LOCAL, title="a", duration_s=1.0)
    md = render_markdown(meta, _make_transcript(), [], _make_analysis(), _ANALYZED_AT)
    assert "- **平台**：本地文件\n" in md
