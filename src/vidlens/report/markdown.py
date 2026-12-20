"""Markdown 文档渲染器。

把分析结果、截图和转写文本排版为 Markdown 格式的图文报告。
"""

from __future__ import annotations

import logging
import shutil
from datetime import datetime
from pathlib import Path

from vidlens.analysis_schema import (
    ContentAnalysis,
    Difficulty,
    ProjectAnalysis,
    Recommendation,
    VideoAnalysis,
    VideoType,
)
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    PLATFORM_NAMES,
    Frame,
    Transcript,
    TranscriptSource,
    VideoMeta,
    format_timestamp,
    timestamp_url,
)

logger = logging.getLogger(__name__)

_DIFFICULTY_NAMES: dict[Difficulty, str] = {
    Difficulty.LOW: "低",
    Difficulty.MEDIUM: "中",
    Difficulty.HIGH: "高",
}

_RECOMMENDATION_NAMES: dict[Recommendation, str] = {
    Recommendation.NEW_PROJECT_REFERENCE: "可作为新项目参考",
    Recommendation.CONTENT_SUMMARY: "仅作内容汇总",
}

_VIDEO_TYPE_NAMES: dict[VideoType, str] = {
    VideoType.PROJECT: "项目型",
    VideoType.CONTENT: "内容型",
}


def _fmt_ts(meta: VideoMeta, seconds: float) -> str:
    """格式化时间戳，YouTube 生成可跳转链接，其余平台纯文本。"""
    ts_str = format_timestamp(seconds)
    url = timestamp_url(meta, seconds)
    if url:
        return f"[{ts_str}]({url})"
    return ts_str


def _image_line(frame: Frame, meta: VideoMeta) -> list[str]:
    """生成截图的 Markdown 图片行 + 说明行（空行分隔，让说明独立成段）。"""
    img_id = frame.id
    ts_str = format_timestamp(frame.t)
    url = timestamp_url(meta, frame.t)
    img_path = f"images/{img_id}.jpg"
    caption = f"*{img_id} · [{ts_str}]({url})*" if url else f"*{img_id} · {ts_str}*"
    # 空行隔开图片与说明，使说明在 HTML 中独立成 <p> 而非与 <img> 同段
    return [f"![{img_id} · {ts_str}]({img_path})", "", caption]


def _render_project(
    analysis: ProjectAnalysis,
    meta: VideoMeta,
    frames: list[Frame],
    referenced: set[str],
) -> list[str]:
    """渲染项目型正文各节，同时收集已引用截图 ID 到 referenced。"""
    lines: list[str] = []
    frame_map = {f.id: f for f in frames}

    def add_frames(frame_ids: list[str]) -> None:
        for fid in frame_ids:
            if fid in frame_map:
                referenced.add(fid)
                lines.extend(["", *_image_line(frame_map[fid], meta)])

    # 摘要
    lines.append("## 产品摘要")
    lines.append("")
    lines.append(analysis.product_summary or "（无）")

    # 功能清单
    lines.append("")
    lines.append("## 功能清单")
    if analysis.features:
        for feat in analysis.features:
            lines.append("")
            lines.append(f"### {feat.name}")
            lines.append(feat.description)
            add_frames(feat.frame_ids)
    else:
        lines.append("")
        lines.append("（无）")

    # 页面拆解
    lines.append("")
    lines.append("## 页面拆解")
    if analysis.pages:
        for page in analysis.pages:
            lines.append("")
            lines.append(f"### {page.name}")
            lines.append(page.description)
            add_frames(page.frame_ids)
    else:
        lines.append("")
        lines.append("（无）")

    # 交互流程
    lines.append("")
    lines.append("## 交互流程")
    if analysis.interaction_flow:
        lines.append("")
        for i, step in enumerate(analysis.interaction_flow, 1):
            lines.append(f"{i}. {step}")
    else:
        lines.append("")
        lines.append("（无）")

    # 技术栈推测
    lines.append("")
    lines.append("## 技术栈推测")
    if analysis.tech_stack:
        lines.append("")
        for tech in analysis.tech_stack:
            lines.append(f"- **{tech.item}**：{tech.evidence}")
    else:
        lines.append("")
        lines.append("（无）")

    # 复刻难度
    lines.append("")
    lines.append("## 复刻难度")
    lines.append("")
    difficulty_name = _DIFFICULTY_NAMES.get(analysis.difficulty, str(analysis.difficulty))
    lines.append(f"**{difficulty_name}**  {analysis.difficulty_reason or ''}")

    # 结论
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(analysis.worth_building or "（无）")
    if analysis.differentiation:
        lines.append("")
        lines.append("**差异化方向：**")
        lines.append("")
        for d in analysis.differentiation:
            lines.append(f"- {d}")

    return lines


def _render_content(
    analysis: ContentAnalysis,
    meta: VideoMeta,
    frames: list[Frame],
    referenced: set[str],
) -> list[str]:
    """渲染内容型正文各节，同时收集已引用截图 ID 到 referenced。"""
    lines: list[str] = []
    frame_map = {f.id: f for f in frames}

    def add_frames(frame_ids: list[str]) -> None:
        for fid in frame_ids:
            if fid in frame_map:
                referenced.add(fid)
                lines.extend(["", *_image_line(frame_map[fid], meta)])

    # 一句话总结
    lines.append("## 一句话总结")
    lines.append("")
    lines.append(analysis.one_liner or "（无）")

    # 核心观点
    lines.append("")
    lines.append("## 核心观点")
    if analysis.core_views:
        lines.append("")
        for v in analysis.core_views:
            lines.append(f"- {v}")
    else:
        lines.append("")
        lines.append("（无）")

    # 要点
    lines.append("")
    lines.append("## 要点")
    if analysis.key_points:
        for kp in analysis.key_points:
            lines.append("")
            lines.append(f"### {kp.title}")
            if kp.timestamp_s is not None:
                ts_link = _fmt_ts(meta, kp.timestamp_s)
                lines.append(f"*时间：{ts_link}*")
            lines.append(kp.detail)
            add_frames(kp.frame_ids)
    else:
        lines.append("")
        lines.append("（无）")

    # 金句摘录
    lines.append("")
    lines.append("## 金句摘录")
    if analysis.quotes:
        lines.append("")
        for q in analysis.quotes:
            if q.timestamp_s is not None:
                ts_link = _fmt_ts(meta, q.timestamp_s)
                lines.append(f"> {q.text}（{ts_link}）")
            else:
                lines.append(f"> {q.text}")
    else:
        lines.append("")
        lines.append("（无）")

    # 适合人群
    lines.append("")
    lines.append("## 适合人群")
    if analysis.audience:
        lines.append("")
        for a in analysis.audience:
            lines.append(f"- {a}")
    else:
        lines.append("")
        lines.append("（无）")

    # 结论
    lines.append("")
    lines.append("## 结论")
    lines.append("")
    lines.append(analysis.worth_deeper or "（无）")
    if analysis.extensions:
        lines.append("")
        lines.append("**相关延伸：**")
        lines.append("")
        for ext in analysis.extensions:
            lines.append(f"- {ext}")

    return lines


def render_markdown(
    meta: VideoMeta,
    transcript: Transcript,
    frames: list[Frame],
    analysis: VideoAnalysis,
    analyzed_at: datetime,
    analyzed_by: str | None = None,
) -> str:
    """渲染完整 Markdown 文档字符串（纯函数，便于测试）。

    analyzed_at 带时区时换成本机时区显示（与网页一致）；analyzed_by 为分析模型显示名，
    为 None 时不输出该行。
    """
    lines: list[str] = []
    referenced: set[str] = set()

    # ── 固定头部 ──────────────────────────────────────────────────
    title = meta.title or ("未命名音频" if meta.audio_only else "未命名视频")
    lines.append(f"# {title}")
    lines.append("")

    platform_name = PLATFORM_NAMES.get(meta.platform, str(meta.platform))
    if meta.audio_only:
        platform_name = f"{platform_name}（音频）"
    duration_str = format_timestamp(meta.duration_s) if meta.duration_s is not None else "未知"
    video_url = meta.url
    type_name = _VIDEO_TYPE_NAMES.get(analysis.video_type, str(analysis.video_type))
    confidence_pct = round(analysis.confidence * 100)
    rec_name = _RECOMMENDATION_NAMES.get(analysis.recommendation, str(analysis.recommendation))
    local_at = analyzed_at.astimezone() if analyzed_at.tzinfo is not None else analyzed_at
    analyzed_str = local_at.strftime("%Y-%m-%d %H:%M")

    lines.append(f"- **平台**：{platform_name}")
    lines.append(f"- **作者**：{meta.uploader or '（未知）'}")
    lines.append(f"- **时长**：{duration_str}")
    # 本地上传：显示「来源文件」而非「原链接」
    from vidlens.models import Platform as _Platform

    if meta.platform == _Platform.LOCAL:
        local_display = meta.url.removeprefix("local:")
        lines.append(f"- **来源文件**：{local_display}")
    else:
        lines.append(f"- **原链接**：{video_url}")
    lines.append(f"- **分析时间**：{analyzed_str}")
    if analyzed_by:
        # 模型名来自配置，折叠空白，避免换行破坏头部结构
        lines.append(f"- **分析模型**：{' '.join(analyzed_by.split())}")
    lines.append(f"- **类型判定**：{type_name}（置信度 {confidence_pct}%）  {analysis.type_reason}")
    lines.append(f"- **建议结论**：{rec_name}  {analysis.recommendation_reason}")

    # ── 正文（按类型）──────────────────────────────────────────────
    lines.append("")
    lines.append("---")
    lines.append("")

    if analysis.video_type == VideoType.PROJECT and analysis.project is not None:
        lines.extend(_render_project(analysis.project, meta, frames, referenced))
    elif analysis.video_type == VideoType.CONTENT and analysis.content is not None:
        lines.extend(_render_content(analysis.content, meta, frames, referenced))

    # ── 其他截图（未引用的）────────────────────────────────────────
    unreferenced = [f for f in frames if f.id not in referenced]
    if unreferenced:
        lines.append("")
        lines.append("## 其他截图")
        for frame in unreferenced:
            lines.append("")
            lines.extend(_image_line(frame, meta))

    # ── 附录：完整转写 ─────────────────────────────────────────────
    lines.append("")
    lines.append("---")
    lines.append("")
    lines.append("## 附录：完整转写")
    lines.append("")

    if transcript.source == TranscriptSource.NONE:
        lines.append("未检测到语音。")
    else:
        source_label = _transcript_appendix_label(transcript)
        lines.append(source_label)
        lines.append("")
        for seg in transcript.segments:
            ts_link = _fmt_ts(meta, seg.start)
            lines.append(f"- [{ts_link}] {seg.text}")

    return "\n".join(lines)


def _transcript_appendix_label(transcript: Transcript) -> str:
    """生成转写来源的中文说明行。"""
    if transcript.source == TranscriptSource.SUBTITLE:
        lang = transcript.language or ""
        return f"来源：字幕{f'（语言：{lang}）' if lang else ''}"
    # ASR
    lang = transcript.language or ""
    return f"来源：语音识别{f'（语言：{lang}）' if lang else ''}"


class MarkdownReportRenderer:
    """实现 stages.ReportRenderer 协议。"""

    def render(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        analysis: VideoAnalysis,
        job_dir: Path,
        analyzed_at: datetime,
        analyzed_by: str | None = None,
    ) -> Path:
        """写出 report.md 和 report/images/，返回 report.md 路径。"""
        try:
            return self._render_impl(
                meta, transcript, frames, analysis, job_dir, analyzed_at, analyzed_by
            )
        except VidLensError:
            raise
        except Exception as e:
            raise VidLensError(
                ErrorCode.RENDER_FAILED,
                f"文档渲染失败：{e}",
            ) from e

    def _render_impl(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        analysis: VideoAnalysis,
        job_dir: Path,
        analyzed_at: datetime,
        analyzed_by: str | None = None,
    ) -> Path:
        report_dir = job_dir / "report"
        images_dir = report_dir / "images"
        report_dir.mkdir(parents=True, exist_ok=True)
        images_dir.mkdir(parents=True, exist_ok=True)

        # 渲染 Markdown 内容
        md_content = render_markdown(meta, transcript, frames, analysis, analyzed_at, analyzed_by)

        # 写入 report.md
        report_path = report_dir / "report.md"
        report_path.write_text(md_content, encoding="utf-8")

        # 复制所有截图到 images/
        for frame in frames:
            src = job_dir / frame.path
            dst = images_dir / f"{frame.id}.jpg"
            if src.exists():
                shutil.copy2(src, dst)
            else:
                logger.warning("截图文件不存在，跳过：%s", src)

        logger.info("报告已生成：%s", report_path)
        return report_path
