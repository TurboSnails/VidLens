"""分析结果后处理（各分析模型共用）：截断置信度、移除非法截图引用、补齐缺失分支。"""

from __future__ import annotations

from vidlens.analysis_schema import (
    ContentAnalysis,
    Feature,
    KeyPoint,
    PageBreakdown,
    ProjectAnalysis,
    VideoAnalysis,
    VideoType,
)
from vidlens.models import Frame

# 分析结果不完整时的统一提示（各分析模型共用）
INCOMPLETE_MSG = "分析结果不完整（输出被截断或结构不符合预期），可重试"


def _strip_invalid_frame_ids(frame_ids: list[str], valid: frozenset[str]) -> list[str]:
    """移除不在 valid 集合中的帧 ID，保留其余顺序。"""
    return [fid for fid in frame_ids if fid in valid]


def _clean_project(project: ProjectAnalysis, valid: frozenset[str]) -> ProjectAnalysis:
    """移除 ProjectAnalysis 中引用了不存在截图的帧 ID（要点本身保留）。"""
    cleaned_features: list[Feature] = []
    for f in project.features:
        cleaned_features.append(
            Feature(
                name=f.name,
                description=f.description,
                frame_ids=_strip_invalid_frame_ids(f.frame_ids, valid),
            )
        )
    cleaned_pages: list[PageBreakdown] = []
    for p in project.pages:
        cleaned_pages.append(
            PageBreakdown(
                name=p.name,
                description=p.description,
                frame_ids=_strip_invalid_frame_ids(p.frame_ids, valid),
            )
        )
    return ProjectAnalysis(
        product_summary=project.product_summary,
        features=cleaned_features,
        pages=cleaned_pages,
        interaction_flow=project.interaction_flow,
        tech_stack=project.tech_stack,
        difficulty=project.difficulty,
        difficulty_reason=project.difficulty_reason,
        worth_building=project.worth_building,
        differentiation=project.differentiation,
    )


def _clean_content(content: ContentAnalysis, valid: frozenset[str]) -> ContentAnalysis:
    """移除 ContentAnalysis 中引用了不存在截图的帧 ID（要点本身保留）。"""
    cleaned_key_points: list[KeyPoint] = []
    for kp in content.key_points:
        cleaned_key_points.append(
            KeyPoint(
                title=kp.title,
                detail=kp.detail,
                timestamp_s=kp.timestamp_s,
                frame_ids=_strip_invalid_frame_ids(kp.frame_ids, valid),
            )
        )
    return ContentAnalysis(
        one_liner=content.one_liner,
        core_views=content.core_views,
        key_points=cleaned_key_points,
        quotes=content.quotes,
        audience=content.audience,
        worth_deeper=content.worth_deeper,
        extensions=content.extensions,
    )


def _empty_project() -> ProjectAnalysis:
    """返回字段为空的 ProjectAnalysis（用于类型不符时补齐）。"""
    from vidlens.analysis_schema import Difficulty

    return ProjectAnalysis(
        product_summary="",
        features=[],
        pages=[],
        interaction_flow=[],
        tech_stack=[],
        difficulty=Difficulty.MEDIUM,
        difficulty_reason="",
        worth_building="",
        differentiation=[],
    )


def _empty_content() -> ContentAnalysis:
    """返回字段为空的 ContentAnalysis（用于类型不符时补齐）。"""
    return ContentAnalysis(
        one_liner="",
        core_views=[],
        key_points=[],
        quotes=[],
        audience=[],
        worth_deeper="",
        extensions=[],
    )


def postprocess(result: VideoAnalysis, frames: list[Frame]) -> VideoAnalysis:
    """后处理：截断置信度、移除非法帧引用、补齐缺失分支。"""
    valid_ids = frozenset(f.id for f in frames)

    # 1. 截断置信度到 [0, 1]
    confidence = max(0.0, min(1.0, result.confidence))

    # 2. 清理帧引用
    project = result.project
    if project is not None:
        project = _clean_project(project, valid_ids)

    content = result.content
    if content is not None:
        content = _clean_content(content, valid_ids)

    # 3. 补齐缺失分支
    if result.video_type == VideoType.PROJECT and project is None:
        project = _empty_project()
    if result.video_type == VideoType.CONTENT and content is None:
        content = _empty_content()

    return VideoAnalysis(
        video_type=result.video_type,
        confidence=confidence,
        type_reason=result.type_reason,
        recommendation=result.recommendation,
        recommendation_reason=result.recommendation_reason,
        summary=result.summary,
        project=project,
        content=content,
    )
