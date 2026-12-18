"""WebVTT 字幕解析与清理。

``parse_vtt(text)`` → ``list[TranscriptSegment]``

清理规则：
- 去掉 WEBVTT 头、NOTE/STYLE 块、cue 序号与 cue 设置行
- 去掉 <c>/<b>/<i>/<u> 等标签、时间戳标签 <00:00:01.000>
- 去掉 HTML 实体（&amp; &lt; &gt; &nbsp; 等）
- 合并完全相同的相邻文本（YouTube 滚动重复），时间范围合并
- 丢弃空段
"""

from __future__ import annotations

import html
import re

from vidlens.models import TranscriptSegment

# 匹配 hh:mm:ss.ttt 或 mm:ss.ttt
_TIME_RE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})\.(\d{3})")

# cue 时间行：00:00.000 --> 00:05.000 [可选位置设置]
_CUE_TIMING_RE = re.compile(
    r"^(?:(?:\d+):)?(?:\d{1,2}):(?:\d{2})\.(?:\d{3})"
    r"\s+-->\s+"
    r"(?:(?:\d+):)?(?:\d{1,2}):(?:\d{2})\.(?:\d{3})"
)

# 行内时间戳标签 <00:00:01.000>
_INLINE_TIMESTAMP_RE = re.compile(r"<\d{2}:\d{2}[:.]\d{3}>")

# 其他标签（含 <c.classname> 结构）
_TAG_RE = re.compile(r"<[^>]+>")


def _parse_time(s: str) -> float:
    """把 hh:mm:ss.ttt 或 mm:ss.ttt 解析为秒（float）。"""
    m = _TIME_RE.search(s)
    if not m:
        raise ValueError(f"无法解析时间：{s!r}")
    hours = int(m.group(1)) if m.group(1) is not None else 0
    minutes = int(m.group(2))
    seconds = int(m.group(3))
    millis = int(m.group(4))
    return hours * 3600 + minutes * 60 + seconds + millis / 1000.0


def _clean_text(raw: str) -> str:
    """去掉标签并解码 HTML 实体。"""
    text = _INLINE_TIMESTAMP_RE.sub("", raw)
    text = _TAG_RE.sub("", text)
    text = html.unescape(text)
    return text.strip()


def parse_vtt(text: str) -> list[TranscriptSegment]:
    """解析 WebVTT 文本，返回清理后的 ``TranscriptSegment`` 列表。"""
    lines = text.splitlines()

    # 状态机
    segments: list[TranscriptSegment] = []
    i = 0
    n = len(lines)

    # 跳过 WEBVTT 头（第一行以 WEBVTT 开头）
    if lines and lines[0].startswith("WEBVTT"):
        i = 1

    while i < n:
        line = lines[i].strip()

        # 跳过空行
        if not line:
            i += 1
            continue

        # 跳过 NOTE 块
        if line.startswith("NOTE"):
            i += 1
            while i < n and lines[i].strip():
                i += 1
            continue

        # 跳过 STYLE 块
        if line.startswith("STYLE"):
            i += 1
            while i < n and lines[i].strip():
                i += 1
            continue

        # 检测 cue 时间行
        if _CUE_TIMING_RE.match(line):
            # 解析时间
            arrow_idx = line.index("-->")
            start_str = line[:arrow_idx].strip()
            rest = line[arrow_idx + 3 :].strip()
            # cue 设置在第一个空格之后（position、align 等）
            end_str = rest.split()[0] if rest else rest

            try:
                start = _parse_time(start_str)
                end = _parse_time(end_str)
            except ValueError:
                i += 1
                continue

            # 收集 cue 文本行（到下一个空行为止）
            i += 1
            cue_lines: list[str] = []
            while i < n and lines[i].strip():
                cue_lines.append(lines[i])
                i += 1

            raw_text = " ".join(cue_lines)
            cleaned = _clean_text(raw_text)
            if cleaned:
                segments.append(TranscriptSegment(start=start, end=end, text=cleaned))
            continue

        # 检测 cue 序号（纯数字行或任意标识符行，后面跟时间行）
        if i + 1 < n and _CUE_TIMING_RE.match(lines[i + 1].strip()):
            # 这是 cue id 行，跳过它，让下一次循环处理时间行
            i += 1
            continue

        # 其他行（REGION 等），跳过
        i += 1

    # 合并完全相同的相邻文本
    merged: list[TranscriptSegment] = []
    for seg in segments:
        if merged and merged[-1].text == seg.text:
            # 合并：扩展时间范围
            prev = merged[-1]
            merged[-1] = TranscriptSegment(
                start=prev.start,
                end=max(prev.end, seg.end),
                text=prev.text,
            )
        else:
            merged.append(seg)

    return merged
