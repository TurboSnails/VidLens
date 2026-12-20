"""Claude 多模态分析器。

ClaudeAnalyzer 实现 stages.Analyzer 协议：
- 调用 claude.beta.messages.create() 获取结构化分析结果
- 先检查 stop_reason，再 model_validate_json，ValidationError → ANALYSIS_INCOMPLETE
- 后处理：截断置信度、移除非法帧引用、补齐缺失分析分支
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import anthropic
import pydantic

from vidlens.analysis.postprocess import INCOMPLETE_MSG, postprocess
from vidlens.analysis.prompt import build_system_prompt, build_user_content
from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import CancelToken, Frame, Transcript, VideoMeta

logger = logging.getLogger(__name__)

# 凭据未配置时的用户可见说明
_CRED_HINT = (
    "未找到可用的 Claude API 凭据（或登录已过期），请在终端执行 `ant auth login`，"
    "或设置环境变量 ANTHROPIC_API_KEY，然后点「重试」"
)

# 改用其他凭据的办法（多处说明复用）
_SWITCH_CRED_HINT = "重新执行 `ant auth login` 登录其他组织，或设置可用的 ANTHROPIC_API_KEY"

# API 返回原因在说明中的最大长度
_MAX_REASON_CHARS = 300

# SDK 无凭据时 TypeError 的特征消息
_AUTH_TYPE_ERROR_MSG = "Could not resolve authentication method"


def _api_reason(e: anthropic.APIStatusError) -> str:
    """API 返回的原因（合并空白并截断），缺失时为空字符串。"""
    raw = e.api_message if isinstance(e.api_message, str) else ""
    reason = " ".join(raw.split())
    if len(reason) > _MAX_REASON_CHARS:
        reason = reason[:_MAX_REASON_CHARS] + "…"
    return reason


def _status_error_to_vidlens(e: anthropic.APIStatusError) -> VidLensError:
    """把 Claude API 错误转成带原因与处理办法的中文说明。

    错误类型由 SDK 按状态码 + error_code 映射，这里按类型判断，不匹配原因文案。
    """
    rid = e.request_id or "未知"
    reason = _api_reason(e)
    logger.warning(
        "Claude API 错误：状态码=%s 类型=%s error_code=%s 请求ID=%s 原因=%s",
        e.status_code,
        e.type,
        e.error_code,
        rid,
        reason,
    )
    # 已归类的错误：中文说明在前，API 原文附在后（如申诉参考号），便于用户处理
    rid_only = f"（请求 ID：{rid}）"
    suffix = f"（API 原因：{reason}；请求 ID：{rid}）" if reason else rid_only

    if isinstance(e, anthropic.OrganizationOnHoldError):
        appeal_url = getattr(e.details, "appeal_url", None)
        appeal = (
            f"组织管理员可在 {appeal_url} 申诉"
            if isinstance(appeal_url, str) and appeal_url
            else "组织管理员可在 Claude Console 申诉"
        )
        msg = (
            f"当前登录的 Claude 组织已被 Anthropic 停用，无法调用模型。{appeal}；"
            f"也可以{_SWITCH_CRED_HINT}，然后点「重试」{suffix}"
        )
        return VidLensError(ErrorCode.LLM_ERROR, msg)

    if isinstance(
        e,
        anthropic.PaymentRequiredError
        | anthropic.EnforcedSpendLimitReachedError
        | anthropic.ContractSpendLimitReachedError,
    ):
        msg = (
            "Claude 账户余额不足或已达到消费上限，请在 Claude Console 的结算（Billing）页面"
            f"处理后点「重试」{suffix}"
        )
        return VidLensError(ErrorCode.LLM_ERROR, msg)

    if isinstance(e, anthropic.RateLimitError):
        msg = f"Claude API 请求过于频繁，已达到速率上限，请稍后点「重试」{suffix}"
        return VidLensError(ErrorCode.LLM_ERROR, msg)

    if isinstance(e, anthropic.InternalServerError):
        msg = f"Claude 服务暂时繁忙或出错（状态码 {e.status_code}），请稍后点「重试」{suffix}"
        return VidLensError(ErrorCode.LLM_ERROR, msg)

    if isinstance(e, anthropic.AuthenticationError):
        msg = (
            "Claude 凭据无效或已过期，请在终端重新执行 `ant auth login`，"
            f"或检查 ANTHROPIC_API_KEY 是否正确，然后点「重试」{suffix}"
        )
        return VidLensError(ErrorCode.LLM_NOT_CONFIGURED, msg)

    if isinstance(e, anthropic.PermissionDeniedError):
        detail = f"：{reason}" if reason else ""
        msg = f"当前 Claude 凭据没有调用模型的权限{detail}。可以{_SWITCH_CRED_HINT}{rid_only}"
        return VidLensError(ErrorCode.LLM_NOT_CONFIGURED, msg)

    detail = f"：{reason}" if reason else ""
    msg = f"Claude API 调用失败（状态码 {e.status_code}）{detail}{rid_only}"
    return VidLensError(ErrorCode.LLM_ERROR, msg)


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
        except TypeError as e:
            if _AUTH_TYPE_ERROR_MSG in str(e):
                raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e
            raise
        except anthropic.CredentialsError as e:
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e

    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
        *,
        cancel: CancelToken | None = None,
    ) -> VideoAnalysis:
        """调用 Claude 分析视频内容，返回经后处理的 VideoAnalysis。

        请求发出后无法撤回：中途取消由流水线放弃等待（cancel-analysis design D4）。
        """
        if cancel is not None:
            cancel.raise_if_cancelled()
        client = self._get_client()

        system = build_system_prompt()
        user_content = build_user_content(meta, transcript, frames, job_dir)

        logger.info(
            "开始分析：模型=%s effort=%s 截图数=%d",
            self._settings.model,
            self._settings.effort,
            len(frames),
        )

        # 结构化输出：transform_schema 是 SDK 公开接口，与 parse() 内部生成的 schema 一致
        json_format = {"type": "json_schema", "schema": anthropic.transform_schema(VideoAnalysis)}

        try:
            response = client.beta.messages.create(
                model=self._settings.model,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": self._settings.effort, "format": json_format},
                system=system,
                messages=[{"role": "user", "content": user_content}],
            )
        except TypeError as e:
            if _AUTH_TYPE_ERROR_MSG in str(e):
                raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e
            raise
        except anthropic.CredentialsError as e:
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _CRED_HINT) from e
        except anthropic.APIStatusError as e:
            raise _status_error_to_vidlens(e) from e
        except anthropic.APIConnectionError as e:
            raise VidLensError(
                ErrorCode.LLM_ERROR,
                "网络连接失败，请检查网络后重试",
            ) from e

        # 1. 先检查 stop_reason（截断/拒答在 JSON 解析之前处理）
        stop_reason = response.stop_reason
        if stop_reason == "refusal":
            raise VidLensError(
                ErrorCode.ANALYSIS_REFUSED,
                "模型拒绝分析此视频内容",
            )
        if stop_reason == "max_tokens":
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG)

        # 2. 提取文本块
        text_block = next((b for b in response.content if b.type == "text"), None)
        if text_block is None:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG)

        # 3. 解析 JSON → ValidationError 映射为 ANALYSIS_INCOMPLETE
        try:
            result = VideoAnalysis.model_validate_json(text_block.text)
        except pydantic.ValidationError as e:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG) from e

        logger.info("分析完成：类型=%s 置信度=%.2f", result.video_type, result.confidence)
        return postprocess(result, frames)
