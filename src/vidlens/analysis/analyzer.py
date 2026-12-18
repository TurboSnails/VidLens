"""Claude 多模态分析器。

ClaudeAnalyzer 实现 stages.Analyzer 协议：
- 调用 claude.beta.messages.parse() 获取结构化分析结果
- 处理拒答、截断等异常情况
- 后处理：截断置信度、移除非法帧引用、补齐缺失分析分支
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic

from vidlens.analysis.prompt import build_system_prompt, build_user_content
from vidlens.analysis_schema import (
    ContentAnalysis,
    Feature,
    KeyPoint,
    PageBreakdown,
    ProjectAnalysis,
    VideoAnalysis,
    VideoType,
)
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import Frame, Transcript, VideoMeta

logger = logging.getLogger(__name__)

# 凭据未配置时的用户可见说明
_CRED_HINT = (
    "未找到 Claude API 凭据，请在终端执行 `ant auth login`，或设置环境变量 ANTHROPIC_API_KEY"
)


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


def _postprocess(result: VideoAnalysis, frames: list[Frame]) -> VideoAnalysis:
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


class ClaudeAnalyzer:
    """调用 Claude 多模态模型进行视频内容分析，实现 stages.Analyzer 协议。"""

    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory

    def _get_client(self) -> Any:
        """创建或获取 Claude 客户端。凭据不可用时抛出 LLM_NOT_CONFIGURED。"""
        try:
            if self._client_factory is not None:
                return self._client_factory()
            return anthropic.Anthropic()
        except (TypeError, anthropic.CredentialsError) as e:
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e

    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
    ) -> VideoAnalysis:
        """调用 Claude 分析视频内容，返回经后处理的 VideoAnalysis。"""
        client = self._get_client()

        system = build_system_prompt()
        user_content = build_user_content(meta, transcript, frames, job_dir)

        logger.info(
            "开始分析：模型=%s effort=%s 截图数=%d",
            self._settings.model,
            self._settings.effort,
            len(frames),
        )

        try:
            response = client.beta.messages.parse(
                model=self._settings.model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": self._settings.effort},
                system=system,
                messages=[{"role": "user", "content": user_content}],
                output_format=VideoAnalysis,
            )
        except (TypeError, anthropic.CredentialsError) as e:
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as e:
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e
        except anthropic.APIStatusError as e:
            rid = e.request_id or "未知"
            msg = f"Claude API 调用失败（状态码 {e.status_code}，请求 ID：{rid}）"
            raise VidLensError(ErrorCode.LLM_ERROR, msg) from e
        except anthropic.APIConnectionError as e:
            raise VidLensError(
                ErrorCode.LLM_ERROR,
                "网络连接失败，请检查网络后重试",
            ) from e

        # 检查 stop_reason
        stop_reason = response.stop_reason
        if stop_reason == "refusal":
            raise VidLensError(
                ErrorCode.ANALYSIS_REFUSED,
                "模型拒绝分析此视频内容",
            )

        result = response.parsed_output
        if stop_reason == "max_tokens" or result is None:
            raise VidLensError(
                ErrorCode.ANALYSIS_INCOMPLETE,
                "分析结果不完整（输出被截断或结构不符合预期），可重试",
            )

        logger.info("分析完成：类型=%s 置信度=%.2f", result.video_type, result.confidence)
        return _postprocess(result, frames)
