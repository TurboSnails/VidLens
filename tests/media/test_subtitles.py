"""测试 media/subtitles.py 的 WebVTT 解析逻辑。

spec 场景对照：
- 使用字幕 (transcription/使用字幕)
- 字幕清理 (transcription/字幕清理)
"""

from pathlib import Path

import pytest

from vidlens.media.subtitles import parse_vtt

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# 场景：使用字幕
# ---------------------------------------------------------------------------


class TestParseVtt:
    """parse_vtt 基础功能：分段、时间戳、文本。"""

    def test_basic_segments(self) -> None:
        """使用字幕：解析干净的 VTT 返回正确分段数量和内容。"""
        text = (FIXTURES / "sample_clean.vtt").read_text()
        segs = parse_vtt(text)
        assert len(segs) == 3
        assert segs[0].text == "Hello, welcome to this video."
        assert segs[0].start == pytest.approx(0.0)
        assert segs[0].end == pytest.approx(2.5)

    def test_time_format_mm_ss(self) -> None:
        """使用字幕：mm:ss.ttt 时间格式正确解析。"""
        vtt = "WEBVTT\n\n00:01.000 --> 00:03.500\nHello\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert segs[0].start == pytest.approx(1.0)
        assert segs[0].end == pytest.approx(3.5)

    def test_time_format_hh_mm_ss(self) -> None:
        """使用字幕：hh:mm:ss.ttt 时间格式正确解析。"""
        vtt = "WEBVTT\n\n01:02:03.000 --> 01:02:05.500\nHello\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert segs[0].start == pytest.approx(3723.0)
        assert segs[0].end == pytest.approx(3725.5)

    def test_empty_vtt(self) -> None:
        """空 VTT 文件返回空列表。"""
        segs = parse_vtt("WEBVTT\n\n")
        assert segs == []

    def test_no_header(self) -> None:
        """无 WEBVTT 头也能解析。"""
        vtt = "00:00:01.000 --> 00:00:03.000\nTest segment\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert segs[0].text == "Test segment"


# ---------------------------------------------------------------------------
# 场景：字幕清理
# ---------------------------------------------------------------------------


class TestCleanup:
    """parse_vtt 清理：标签、实体、空段、重复行。"""

    def test_remove_note_blocks(self) -> None:
        """字幕清理：NOTE 块被跳过。"""
        text = (FIXTURES / "sample_dirty.vtt").read_text()
        segs = parse_vtt(text)
        # NOTE 块不应产生分段
        for seg in segs:
            assert "NOTE" not in seg.text
            assert "This is a note" not in seg.text

    def test_remove_style_blocks(self) -> None:
        """字幕清理：STYLE 块被跳过。"""
        text = (FIXTURES / "sample_dirty.vtt").read_text()
        segs = parse_vtt(text)
        for seg in segs:
            assert "cue" not in seg.text
            assert "color" not in seg.text

    def test_remove_inline_tags(self) -> None:
        """字幕清理：<c>、<b>、时间戳标签被去除（HTML 实体解码后的 < 除外）。"""
        text = (FIXTURES / "sample_dirty.vtt").read_text()
        segs = parse_vtt(text)
        texts = [s.text for s in segs]
        combined = " ".join(texts)
        # VTT 标签（<c>、<b> 等）不应出现
        import re

        assert not re.search(r"<[a-z/]", combined), f"VTT 标签残留：{combined!r}"
        # 时间戳标签（<00:00:01.000>）不应出现
        assert not re.search(r"<\d{2}:\d{2}[:.]\d{3}>", combined)

    def test_html_entity_decoding(self) -> None:
        """字幕清理：HTML 实体被解码（&amp; → &，&lt; → <，&gt; → >）。"""
        text = (FIXTURES / "sample_dirty.vtt").read_text()
        segs = parse_vtt(text)
        # 第二/三段含 &amp; 和 &lt; &gt;
        combined = " ".join(s.text for s in segs)
        assert "&amp;" not in combined
        assert "&lt;" not in combined
        assert "&gt;" not in combined
        assert "&" in combined  # 实体解码后应该有 &

    def test_discard_empty_segments(self) -> None:
        """字幕清理：空段被丢弃。"""
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n\n\n00:00:04.000 --> 00:00:06.000\nHello\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert segs[0].text == "Hello"

    def test_cue_id_skipped(self) -> None:
        """字幕清理：cue 序号行（数字）不出现在文本中。"""
        text = (FIXTURES / "sample_dirty.vtt").read_text()
        segs = parse_vtt(text)
        for seg in segs:
            assert seg.text.strip().isdigit() is False

    def test_cue_settings_skipped(self) -> None:
        """字幕清理：cue 设置（position/align）不出现在文本中。"""
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000 position:10% align:start\nHello\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert "position" not in segs[0].text
        assert "align" not in segs[0].text

    def test_rolling_duplicate_merge(self) -> None:
        """字幕清理：完全相同的相邻文本合并，时间范围合并。"""
        text = (FIXTURES / "sample_rolling.vtt").read_text()
        segs = parse_vtt(text)
        # "First line of speech" 出现 3 次，应合并为 1 段
        texts = [s.text for s in segs]
        assert texts.count("First line of speech") == 1
        # 合并后时间范围应覆盖 1.0 ~ 4.0
        first = next(s for s in segs if s.text == "First line of speech")
        assert first.start == pytest.approx(1.0)
        assert first.end == pytest.approx(4.0)

    def test_non_adjacent_duplicates_not_merged(self) -> None:
        """字幕清理：非相邻的相同文本不合并。"""
        vtt = (
            "WEBVTT\n\n"
            "00:00:01.000 --> 00:00:02.000\nHello\n\n"
            "00:00:02.000 --> 00:00:03.000\nWorld\n\n"
            "00:00:03.000 --> 00:00:04.000\nHello\n"
        )
        segs = parse_vtt(vtt)
        texts = [s.text for s in segs]
        assert texts.count("Hello") == 2  # 不合并

    def test_inline_timestamp_removed(self) -> None:
        """字幕清理：<00:00:01.000> 形式的行内时间戳被去除。"""
        vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:05.000\nHello <00:00:02.000>World\n"
        segs = parse_vtt(vtt)
        assert len(segs) == 1
        assert segs[0].text == "Hello World"
