"""构造发给 Claude 的多模态请求内容。

模块职责：
- build_system_prompt()：返回中文系统提示
- build_user_content()：返回 user messages content list，
  包含说明文字、视频元数据、截图（带标注）、转写文本
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path

from vidlens.models import (
    Frame,
    Transcript,
    TranscriptSource,
    VideoMeta,
    format_timestamp,
)

logger = logging.getLogger(__name__)


def build_system_prompt() -> str:
    """返回发给 Claude 的中文系统提示。"""
    return """\
你是一位专业的视频内容分析师。你的任务是分析用户提供的视频（包含截图和转写文本），\
判断视频类型并提供结构化分析报告。

## 视频类型定义

- **项目型**（project）：展示某个具体产品、App、工具或技术实现的视频，核心是"某个可运行的东西"。\
典型场景：产品演示、App 功能介绍、技术项目展示、开源工具介绍。
- **内容型**（content）：传递知识、观点、教程或故事的视频，核心是"某种信息或洞察"。\
典型场景：技术教程、行业分析、观点分享、知识科普。

## 填写规则

- `video_type`：判断为哪种类型就填哪个（`project` 或 `content`）
- `project`：视频类型为 project 时填写，content 时为 null
- `content`：视频类型为 content 时填写，project 时为 null
- `frame_ids`：**只能使用本次提供的截图编号**（如 F01、F02……），不得捏造不存在的编号
- `timestamp_s`：用秒数表示（浮点数），未知时为 null
- **所有文字输出使用简体中文**（包括分析内容、描述、观点等）
- `confidence`：0 到 1 之间的浮点数，表示你对类型判断的把握程度

## 判断标准

判断核心是：视频主角是"某个具体系统/产品"还是"某种知识/观点"？\
如果视频大量展示软件界面、演示功能操作，则倾向项目型；\
如果视频重点是讲解概念、分享经验、表达看法，则倾向内容型。
"""


def _format_frame_label(frame: Frame) -> str:
    """格式化截图标注文本。"""
    ts = format_timestamp(frame.t)
    return f"[{frame.id} @ {ts}]"


def _read_frame_base64(frame: Frame, job_dir: Path) -> str:
    """读取截图并返回 base64 编码字符串。日志不打印 base64 内容。"""
    frame_path = job_dir / frame.path
    data = frame_path.read_bytes()
    logger.debug("已读取截图 %s（%d 字节）", frame.id, len(data))
    return base64.standard_b64encode(data).decode("utf-8")


def _build_transcript_text(transcript: Transcript) -> str:
    """把转写内容格式化为带时间戳的文本。"""
    if transcript.source == TranscriptSource.NONE or not transcript.segments:
        return "未检测到语音，请仅依据画面内容进行判断。"

    lines: list[str] = []
    for seg in transcript.segments:
        ts = format_timestamp(seg.start)
        lines.append(f"[{ts}] {seg.text}")
    return "\n".join(lines)


def build_user_content(
    meta: VideoMeta,
    transcript: Transcript,
    frames: list[Frame],
    job_dir: Path,
) -> list[dict[str, object]]:
    """构造发给 Claude 的 user content list。

    顺序：任务说明 → 视频元数据 → 截图块（标注 + 图片）→ 转写文本 → 输出要求
    """
    from vidlens.models import PLATFORM_NAMES

    blocks: list[dict[str, object]] = []
    audio_only = meta.audio_only

    # 1. 任务说明
    intro = (
        "请分析以下音频内容（纯音频，没有画面），根据转写文本填写结构化分析报告。"
        if audio_only
        else "请分析以下视频内容，根据截图和转写文本填写结构化分析报告。"
    )
    blocks.append({"type": "text", "text": intro})

    # 2. 视频元数据
    platform_name = PLATFORM_NAMES.get(meta.platform, meta.platform)
    duration_str = format_timestamp(meta.duration_s) if meta.duration_s is not None else "未知"
    # 本地上传：显示「来源文件」而非「链接」
    from vidlens.models import Platform as _Platform

    if meta.platform == _Platform.LOCAL:
        local_display = meta.url.removeprefix("local:")
        source_line = f"- **来源文件**：{local_display}"
    else:
        source_line = f"- **链接**：{meta.url}"
    meta_lines = [
        "## 音频信息" if audio_only else "## 视频信息",
        f"- **标题**：{meta.title or '（无标题）'}",
        f"- **作者**：{meta.uploader or '（未知）'}",
        f"- **平台**：{platform_name}",
        f"- **时长**：{duration_str}",
        source_line,
    ]
    if audio_only:
        meta_lines.append("- **媒体**：纯音频（没有画面）")
    blocks.append({"type": "text", "text": "\n".join(meta_lines)})

    # 3. 截图块（每张截图前一个文本标注，后接图片）
    if frames:
        blocks.append(
            {
                "type": "text",
                "text": f"## 视频截图（共 {len(frames)} 张，按时间排序）",
            }
        )
        for frame in frames:
            # 文本标注
            blocks.append({"type": "text", "text": _format_frame_label(frame)})
            # base64 图片
            img_b64 = _read_frame_base64(frame, job_dir)
            blocks.append(
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": img_b64,
                    },
                }
            )
    elif audio_only:
        blocks.append({"type": "text", "text": "## 截图\n这是一段纯音频，没有截图。"})
    else:
        blocks.append({"type": "text", "text": "## 视频截图\n本次没有提供截图。"})

    # 4. 带时间戳转写（纯音频在流水线中已保证有语音片段）
    transcript_text = _build_transcript_text(transcript)
    source_label = _transcript_source_label(transcript)
    blocks.append(
        {
            "type": "text",
            "text": f"## 转写文本\n{source_label}\n\n{transcript_text}",
        }
    )

    # 5. 输出要求
    if audio_only:
        requirements = (
            "## 输出要求\n"
            "本次没有截图：所有 frame_ids 必须为空数组。\n"
            "请严格按照 JSON schema 填写。所有文字用简体中文。\n"
            "timestamp_s 用秒数。"
        )
    else:
        frame_id_list = "、".join(f.id for f in frames) if frames else "（无截图）"
        requirements = (
            f"## 输出要求\n"
            f"本次提供的截图编号：{frame_id_list}\n"
            "请严格按照 JSON schema 填写。所有文字用简体中文。\n"
            "frame_ids 字段只能使用上方列出的截图编号，timestamp_s 用秒数。"
        )
    blocks.append({"type": "text", "text": requirements})

    return blocks


def _transcript_source_label(transcript: Transcript) -> str:
    """返回转写来源的中文说明。"""
    if transcript.source == TranscriptSource.NONE:
        return "（来源：无语音）"
    if transcript.source == TranscriptSource.SUBTITLE:
        lang = transcript.language or ""
        return f"（来源：字幕{f'，语言：{lang}' if lang else ''}）"
    # ASR
    lang = transcript.language or ""
    return f"（来源：语音识别{f'，语言：{lang}' if lang else ''}）"
