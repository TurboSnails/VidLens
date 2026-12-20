"""测试 report/markdown.py：Markdown 文档生成。

Spec 场景覆盖：
- 头部内容：包含平台、作者、时长、原链接、分析时间、分析模型、类型判定（置信度%）、建议结论
- 内容型文档结构：按顺序出现各节标题，缺少内容的节显示「（无）」
- 截图紧跟要点：要点引用 F03 → 要点下方有 F03 图片，说明带时间戳
- YouTube 时间戳：83s → [01:23](url?t=83s)
- 附录：40 段转写全部出现
- HTML 渲染：头部是 <li> 列表、附录 N 段产生 N 个 <li>、说明不与 <img> 同段
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from PIL import Image

from vidlens.analysis_schema import (
    ContentAnalysis,
    Difficulty,
    Feature,
    KeyPoint,
    PageBreakdown,
    ProjectAnalysis,
    Quote,
    Recommendation,
    TechGuess,
    VideoAnalysis,
    VideoType,
)
from vidlens.errors import VidLensError
from vidlens.models import (
    Frame,
    Platform,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
    VideoMeta,
)
from vidlens.report.export import MarkdownReportExporter
from vidlens.report.markdown import MarkdownReportRenderer, render_markdown

# ── 夹具 ────────────────────────────────────────────────────────────────────


def _make_frames(n: int, tmp_path: Path) -> list[Frame]:
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    frames = []
    for i in range(n):
        fid = f"F{i + 1:02d}"
        fname = f"{fid}.jpg"
        img = Image.new("RGB", (10, 10), color=(i * 20, 0, 0))
        img.save(frames_dir / fname, format="JPEG")
        frames.append(Frame(id=fid, t=float(i * 15), path=f"frames/{fname}"))
    return frames


def _youtube_meta(title: str = "产品演示") -> VideoMeta:
    return VideoMeta(
        url="https://www.youtube.com/watch?v=abc123",
        platform=Platform.YOUTUBE,
        title=title,
        uploader="张三",
        duration_s=300.0,
    )


def _x_meta() -> VideoMeta:
    return VideoMeta(
        url="https://x.com/user/status/123",
        platform=Platform.X,
        title="X 视频",
        uploader="用户A",
        duration_s=60.0,
    )


def _make_project_analysis(frame_ids: list[str] | None = None) -> ProjectAnalysis:
    fids = frame_ids or ["F01"]
    return ProjectAnalysis(
        product_summary="这是一个测试产品",
        features=[Feature(name="核心功能", description="功能描述", frame_ids=fids)],
        pages=[PageBreakdown(name="首页", description="首页说明", frame_ids=fids)],
        interaction_flow=["打开应用", "点击按钮", "查看结果"],
        tech_stack=[TechGuess(item="React", evidence="界面使用了React")],
        difficulty=Difficulty.MEDIUM,
        difficulty_reason="中等难度",
        worth_building="值得做，原因是……",
        differentiation=["差异化1", "差异化2"],
    )


def _make_content_analysis(frame_ids: list[str] | None = None) -> ContentAnalysis:
    fids = frame_ids or ["F01"]
    return ContentAnalysis(
        one_liner="这是内容型视频的一句话总结",
        core_views=["观点1", "观点2"],
        key_points=[
            KeyPoint(
                title="要点1",
                detail="要点1详情",
                timestamp_s=83.0,
                frame_ids=fids,
            )
        ],
        quotes=[Quote(text="金句1", timestamp_s=90.0)],
        audience=["技术人员", "产品经理"],
        worth_deeper="值得深入了解",
        extensions=["延伸1", "延伸2"],
    )


def _project_video_analysis(frame_ids: list[str] | None = None) -> VideoAnalysis:
    return VideoAnalysis(
        video_type=VideoType.PROJECT,
        confidence=0.87,
        type_reason="界面演示明显",
        recommendation=Recommendation.NEW_PROJECT_REFERENCE,
        recommendation_reason="功能完整，值得参考",
        summary="产品摘要",
        project=_make_project_analysis(frame_ids),
        content=None,
    )


def _content_video_analysis(frame_ids: list[str] | None = None) -> VideoAnalysis:
    return VideoAnalysis(
        video_type=VideoType.CONTENT,
        confidence=0.75,
        type_reason="知识分享类",
        recommendation=Recommendation.CONTENT_SUMMARY,
        recommendation_reason="适合做内容汇总",
        summary="内容摘要",
        project=None,
        content=_make_content_analysis(frame_ids),
    )


def _analyzed_at() -> datetime:
    return datetime(2024, 6, 15, 14, 30, 0)


def _simple_transcript(n: int = 3) -> Transcript:
    return Transcript(
        source=TranscriptSource.SUBTITLE,
        language="zh",
        segments=[
            TranscriptSegment(start=float(i * 10), end=float(i * 10 + 9), text=f"片段{i + 1}")
            for i in range(n)
        ],
    )


# ── 测试头部内容 ──────────────────────────────────────────────────────────────


class TestHeaderContent:
    def test_header_contains_all_fields(self) -> None:
        """Spec 场景：头部内容 —— 生成项目型文档，头部包含全部字段。"""
        meta = _youtube_meta(title="我的产品")
        analysis = _project_video_analysis()
        md = render_markdown(
            meta, _simple_transcript(), [], analysis, _analyzed_at(), "Gemini（gemini-x）"
        )

        assert "# 我的产品" in md, "标题应为一级标题"
        assert "YouTube" in md, "平台名"
        assert "张三" in md, "作者"
        assert "05:00" in md, "时长 300s = 05:00"
        assert "https://www.youtube.com/watch?v=abc123" in md, "原链接"
        assert "2024-06-15 14:30" in md, "分析时间"
        assert "- **分析模型**：Gemini（gemini-x）" in md, "分析模型"
        assert "项目型" in md, "类型名"
        assert "87%" in md, "置信度 0.87 → 87%"
        assert "可作为新项目参考" in md, "建议结论"

    def test_unnamed_video_uses_fallback_title(self) -> None:
        """无标题时使用「未命名视频」。"""
        meta = VideoMeta(
            url="https://www.youtube.com/watch?v=xyz",
            platform=Platform.YOUTUBE,
            title=None,
            uploader=None,
            duration_s=None,
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())
        assert "# 未命名视频" in md

    def test_confidence_percentage_format(self) -> None:
        """类型判定显示为「项目型（置信度 87%）」形式。"""
        meta = _youtube_meta()
        analysis = _project_video_analysis()  # confidence=0.87
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())
        assert "项目型（置信度 87%）" in md


# ── 测试内容型文档结构 ─────────────────────────────────────────────────────────


class TestContentTypeStructure:
    def test_content_type_has_all_sections(self) -> None:
        """Spec 场景：内容型文档结构 —— 正文按顺序出现各节标题。"""
        meta = _youtube_meta()
        analysis = _content_video_analysis()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())

        sections = ["一句话总结", "核心观点", "要点", "金句摘录", "适合人群", "结论"]
        for sec in sections:
            assert f"## {sec}" in md, f"应包含节标题：{sec}"

    def test_missing_content_shows_none_placeholder(self) -> None:
        """缺少内容的节显示「（无）」。"""
        empty_content = ContentAnalysis(
            one_liner="摘要",
            core_views=[],  # 空
            key_points=[],  # 空
            quotes=[],  # 空
            audience=[],  # 空
            worth_deeper="值得",
            extensions=[],
        )
        analysis = VideoAnalysis(
            video_type=VideoType.CONTENT,
            confidence=0.8,
            type_reason="理由",
            recommendation=Recommendation.CONTENT_SUMMARY,
            recommendation_reason="理由",
            summary="摘要",
            project=None,
            content=empty_content,
        )
        meta = _youtube_meta()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())

        # 空列表节应显示（无）
        assert "（无）" in md

    def test_section_order_in_content_type(self) -> None:
        """内容型各节按正确顺序出现。"""
        meta = _youtube_meta()
        analysis = _content_video_analysis()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())

        sections = ["一句话总结", "核心观点", "要点", "金句摘录", "适合人群", "结论"]
        positions = [md.index(f"## {sec}") for sec in sections]
        assert positions == sorted(positions), "各节应按指定顺序出现"


# ── 测试截图紧跟要点 ──────────────────────────────────────────────────────────


class TestFrameFollowsKeyPoint:
    def test_frame_image_follows_key_point(self, tmp_path: Path) -> None:
        """Spec 场景：截图紧跟要点 —— 要点引用 F03，该要点下方出现 F03 图片，说明中带时间戳。"""
        # 创建 3 帧，F03 在 t=30s
        frames = _make_frames(3, tmp_path)
        # F03 在 frames[2]，t=30s
        assert frames[2].id == "F03"

        analysis = _content_video_analysis(frame_ids=["F03"])
        meta = _youtube_meta()
        md = render_markdown(meta, _simple_transcript(), frames, analysis, _analyzed_at())

        # 要点标题
        assert "## 要点" in md

        # F03 图片出现在要点1之后
        kp_pos = md.index("### 要点1")
        f03_pos = md.index("![F03")
        assert f03_pos > kp_pos, "F03 图片应在要点1之后出现"

        # 说明行包含时间戳
        assert "F03" in md
        assert "00:30" in md  # t=30s → 00:30

    def test_all_frames_appear_at_least_once(self, tmp_path: Path) -> None:
        """所有截图应至少在文档中出现一次。"""
        frames = _make_frames(3, tmp_path)
        # 只有 F01 被引用，F02、F03 应出现在「其他截图」节
        analysis = _content_video_analysis(frame_ids=["F01"])
        meta = _youtube_meta()
        md = render_markdown(meta, _simple_transcript(), frames, analysis, _analyzed_at())

        for frame in frames:
            assert f"![{frame.id}" in md, f"{frame.id} 应至少出现一次"

    def test_unreferenced_frames_in_other_screenshots_section(self, tmp_path: Path) -> None:
        """未被引用的截图应出现在「其他截图」节。"""
        frames = _make_frames(3, tmp_path)
        analysis = _content_video_analysis(frame_ids=["F01"])
        meta = _youtube_meta()
        md = render_markdown(meta, _simple_transcript(), frames, analysis, _analyzed_at())

        assert "## 其他截图" in md
        # F02、F03 应在「其他截图」节后出现
        other_pos = md.index("## 其他截图")
        f02_pos = md.index("![F02")
        f03_pos = md.index("![F03")
        assert f02_pos > other_pos
        assert f03_pos > other_pos


# ── 测试 YouTube 时间戳 ───────────────────────────────────────────────────────


class TestYoutubeTimestamp:
    def test_youtube_83s_becomes_clickable_link(self) -> None:
        """Spec 场景：YouTube 时间戳 83s → 显示「01:23」并链接到带 t=83s 的原视频地址。"""
        meta = _youtube_meta()  # YouTube 视频
        analysis = _content_video_analysis()  # key_point timestamp_s=83.0
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())

        # 应包含 [01:23](...?t=83s)
        assert "01:23" in md
        assert "t=83s" in md
        # 组合形式：[01:23](url?t=83s)
        assert "[01:23]" in md

    def test_non_youtube_timestamp_is_plain_text(self) -> None:
        """非 YouTube 平台时间戳应为纯文本。"""
        meta = _x_meta()  # X 平台（不支持跳转）
        analysis = _content_video_analysis()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())

        # 应包含时间戳文本但不是链接
        assert "01:23" in md
        # 不应包含 t=83s 参数
        assert "t=83s" not in md


# ── 测试附录 ──────────────────────────────────────────────────────────────────


class TestAppendix:
    def test_40_segments_all_in_appendix(self) -> None:
        """Spec 场景：附录 —— 40 段转写全部出现，每段前有时间戳。"""
        meta = _youtube_meta()
        transcript = Transcript(
            source=TranscriptSource.SUBTITLE,
            language="zh",
            segments=[
                TranscriptSegment(
                    start=float(i * 10),
                    end=float(i * 10 + 9),
                    text=f"这是第{i + 1}段转写内容",
                )
                for i in range(40)
            ],
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())

        assert "## 附录：完整转写" in md

        # 验证 40 段全部出现
        for i in range(40):
            assert f"这是第{i + 1}段转写内容" in md, f"第 {i + 1} 段应出现在附录中"

    def test_appendix_has_timestamp_per_segment(self) -> None:
        """附录每段前应有时间戳。"""
        meta = _youtube_meta()
        transcript = Transcript(
            source=TranscriptSource.SUBTITLE,
            language="zh",
            segments=[
                TranscriptSegment(start=0.0, end=9.0, text="第一段"),
                TranscriptSegment(start=70.0, end=79.0, text="第二段"),
            ],
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())

        # 第一段时间戳 00:00，第二段 01:10
        assert "00:00" in md
        assert "01:10" in md

    def test_appendix_no_speech(self) -> None:
        """无语音时附录显示「未检测到语音」。"""
        meta = _youtube_meta()
        transcript = Transcript(source=TranscriptSource.NONE, segments=[])
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())

        assert "未检测到语音" in md

    def test_appendix_source_label_subtitle(self) -> None:
        """字幕来源时附录标注「来源：字幕」。"""
        meta = _youtube_meta()
        transcript = Transcript(
            source=TranscriptSource.SUBTITLE,
            language="zh",
            segments=[TranscriptSegment(start=0.0, end=5.0, text="内容")],
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())
        assert "来源：字幕" in md

    def test_appendix_source_label_asr(self) -> None:
        """语音识别来源时附录标注「来源：语音识别」。"""
        meta = _youtube_meta()
        transcript = Transcript(
            source=TranscriptSource.ASR,
            language="zh",
            segments=[TranscriptSegment(start=0.0, end=5.0, text="内容")],
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())
        assert "来源：语音识别" in md


# ── 测试 MarkdownReportRenderer ───────────────────────────────────────────────


class TestMarkdownReportRenderer:
    def test_render_creates_report_md(self, tmp_path: Path) -> None:
        """render() 应在 job_dir/report/report.md 写出文件并返回路径。"""
        frames = _make_frames(2, tmp_path)
        meta = _youtube_meta()
        analysis = _project_video_analysis(frame_ids=["F01"])
        renderer = MarkdownReportRenderer()

        result_path = renderer.render(
            meta=meta,
            transcript=_simple_transcript(),
            frames=frames,
            analysis=analysis,
            job_dir=tmp_path,
            analyzed_at=_analyzed_at(),
        )

        assert result_path == tmp_path / "report" / "report.md"
        assert result_path.exists()

    def test_render_copies_all_frames_to_images_dir(self, tmp_path: Path) -> None:
        """render() 应把所有截图复制到 job_dir/report/images/。"""
        frames = _make_frames(3, tmp_path)
        meta = _youtube_meta()
        analysis = _project_video_analysis(frame_ids=["F01"])
        renderer = MarkdownReportRenderer()

        renderer.render(
            meta=meta,
            transcript=_simple_transcript(),
            frames=frames,
            analysis=analysis,
            job_dir=tmp_path,
            analyzed_at=_analyzed_at(),
        )

        images_dir = tmp_path / "report" / "images"
        assert images_dir.exists()
        for frame in frames:
            assert (images_dir / f"{frame.id}.jpg").exists(), f"{frame.id}.jpg 应被复制"

    def test_render_non_vidlens_error_wrapped(self, tmp_path: Path) -> None:
        """render() 中非 VidLensError 异常应包装为 RENDER_FAILED。"""
        from vidlens.errors import ErrorCode

        # 传入不存在的 job_dir，使写文件失败（通过传入一个文件路径作为 job_dir）
        fake_job_dir = tmp_path / "fake_file.txt"
        fake_job_dir.write_text("not a dir")

        renderer = MarkdownReportRenderer()
        with pytest.raises(VidLensError) as exc_info:
            renderer.render(
                meta=_youtube_meta(),
                transcript=_simple_transcript(),
                frames=[],
                analysis=_project_video_analysis(),
                job_dir=fake_job_dir,
                analyzed_at=_analyzed_at(),
            )
        assert exc_info.value.code == ErrorCode.RENDER_FAILED


# ── HTML 渲染断言（排版修复验证）────────────────────────────────────────────────


def _render_to_html(md: str) -> str:
    """把 Markdown 渲染为 HTML（使用 MarkdownReportExporter.preview_html）。"""
    return MarkdownReportExporter().preview_html(md, job_id="test")


class TestMarkdownHtmlRendering:
    """验证 Markdown 渲染为 HTML 后的结构（Issue 3：排版修复）。"""

    def test_header_renders_as_list_items(self) -> None:
        """头部字段应渲染为 <li> 列表项（每项独立，不挤成一段）。"""
        meta = _youtube_meta(title="测试视频")
        analysis = _project_video_analysis()
        md = render_markdown(meta, _simple_transcript(), [], analysis, _analyzed_at())
        html = _render_to_html(md)

        assert "<li>" in html, "头部字段应渲染为列表项 <li>"
        # 至少有7个 <li>：平台/作者/时长/链接/分析时间/类型判定/建议结论
        assert html.count("<li>") >= 7, f"应至少有 7 个 <li>，实际：{html.count('<li>')}"

    def test_appendix_n_segments_produce_n_list_items(self) -> None:
        """附录中 N 段转写应各自产生独立的 <li> 列表项。"""
        meta = _youtube_meta()
        n = 5
        transcript = Transcript(
            source=TranscriptSource.SUBTITLE,
            language="zh",
            segments=[
                TranscriptSegment(
                    start=float(i * 10),
                    end=float(i * 10 + 9),
                    text=f"唯一段落文本_{i + 1}",
                )
                for i in range(n)
            ],
        )
        analysis = _project_video_analysis()
        md = render_markdown(meta, transcript, [], analysis, _analyzed_at())
        html = _render_to_html(md)

        # 附录区域（## 附录 之后）的 li 元素
        appendix_start = html.find("附录：完整转写")
        assert appendix_start != -1, "应包含附录标题"
        appendix_html = html[appendix_start:]

        li_elements = re.findall(r"<li>(.*?)</li>", appendix_html, re.DOTALL)
        segment_items = [
            li for li in li_elements if any(f"唯一段落文本_{i + 1}" in li for i in range(n))
        ]
        assert len(segment_items) == n, f"应有 {n} 个附录段落 <li>，实际：{len(segment_items)}"

    def test_caption_not_in_same_paragraph_as_image(self, tmp_path: Path) -> None:
        """截图说明（斜体）不应与 <img> 在同一 <p> 中。"""
        frames = _make_frames(1, tmp_path)
        analysis = _content_video_analysis(frame_ids=["F01"])
        meta = _youtube_meta()
        md = render_markdown(meta, _simple_transcript(), frames, analysis, _analyzed_at())
        html = _render_to_html(md)

        # 找到每一个独立的 <p>...</p> 块（逐个查找，不跨段落）
        p_blocks: list[str] = []
        pos = 0
        while True:
            p_start = html.find("<p>", pos)
            if p_start == -1:
                break
            p_end = html.find("</p>", p_start)
            if p_end == -1:
                break
            p_blocks.append(html[p_start : p_end + 4])
            pos = p_end + 4

        img_paragraphs = [p for p in p_blocks if "<img" in p]
        assert img_paragraphs, "应至少有一个包含 <img> 的 <p> 段落"
        for p in img_paragraphs:
            assert "<em>" not in p, f"图片段落不应包含说明文字（<em>）：{p[:200]}"


# ── 分析时间时区与分析模型（fix-report-time-and-model）────────────────────


@pytest.fixture
def dubai_tz(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """把本机时区固定为 UTC+4（无夏令时），测试结束后恢复。"""
    import time

    monkeypatch.setenv("TZ", "Asia/Dubai")
    time.tzset()
    yield
    # 先恢复 TZ 再 tzset，后续测试才回到原时区（pytest 之后再 undo 一次无副作用）
    monkeypatch.undo()
    time.tzset()


class TestAnalyzedAtAndModel:
    def test_aware_time_converted_to_local(self, dubai_tz: None) -> None:
        """Scenario: 分析时间用本机时区：UTC 14:55 → 本机 18:55"""
        from datetime import UTC

        at = datetime(2026, 12, 19, 14, 55, tzinfo=UTC)
        md = render_markdown(
            _youtube_meta(), _simple_transcript(), [], _project_video_analysis(), at
        )
        assert "- **分析时间**：2026-12-19 18:55" in md
        assert "14:55" not in md

    def test_naive_time_unchanged(self) -> None:
        md = render_markdown(
            _youtube_meta(), _simple_transcript(), [], _project_video_analysis(), _analyzed_at()
        )
        assert "- **分析时间**：2024-06-15 14:30" in md

    def test_analyzed_by_line(self) -> None:
        """Scenario: 头部写明分析模型，位于分析时间之后"""
        md = render_markdown(
            _youtube_meta(),
            _simple_transcript(),
            [],
            _project_video_analysis(),
            _analyzed_at(),
            analyzed_by="Gemini（gemini-3.8-flash）",
        )
        lines = md.splitlines()
        i = lines.index("- **分析时间**：2024-06-15 14:30")
        assert lines[i + 1] == "- **分析模型**：Gemini（gemini-3.8-flash）"

    def test_no_analyzed_by_no_line(self) -> None:
        md = render_markdown(
            _youtube_meta(), _simple_transcript(), [], _project_video_analysis(), _analyzed_at()
        )
        assert "分析模型" not in md

    def test_analyzed_by_newlines_collapsed(self) -> None:
        """模型名中的换行被折叠，不能在头部插入新的标题行。"""
        md = render_markdown(
            _youtube_meta(),
            _simple_transcript(),
            [],
            _project_video_analysis(),
            _analyzed_at(),
            "Codex（x\n## 注入）",
        )
        assert "- **分析模型**：Codex（x ## 注入）" in md
        assert "\n## 注入" not in md
