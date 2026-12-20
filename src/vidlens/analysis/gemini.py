"""用 Google Gemini API 做视频分析（google-genai SDK）。

GeminiAnalyzer 实现 stages.Analyzer 协议：
- 提示词与 Claude 相同（prompt.build_user_content → parts），截图以内联图片传入
- 用 response_json_schema 约束输出为 VideoAnalysis 结构，解析后做共用后处理
- key 由 SDK 自动从 GEMINI_API_KEY / GOOGLE_API_KEY 读取；日志与说明中不出现 key
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pydantic
from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from vidlens.analysis.parts import ImagePart, TextPart, to_prompt_parts
from vidlens.analysis.postprocess import INCOMPLETE_MSG, postprocess
from vidlens.analysis.prompt import build_system_prompt, build_user_content
from vidlens.analysis.schema_util import strict_json_schema
from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import CancelToken, Frame, Transcript, VideoMeta

logger = logging.getLogger(__name__)

_MAX_REASON_CHARS = 300
_TIMEOUT_MS = 600_000
_MAX_OUTPUT_TOKENS = 32768

_NO_KEY_MSG = (
    "未找到 Gemini API key。请在 Google AI Studio（aistudio.google.com）创建免费 key，"
    "写进服务配置文件的 GEMINI_API_KEY 后重启服务，然后点「重试」"
)
_REFUSED_MSG = "Gemini 拒绝分析此内容（触发了安全限制），可以换一个分析模型重试"

# 因安全原因终止输出的 finish_reason
_SAFETY_FINISH = frozenset(
    {
        types.FinishReason.SAFETY,
        types.FinishReason.PROHIBITED_CONTENT,
        types.FinishReason.BLOCKLIST,
        types.FinishReason.SPII,
        types.FinishReason.RECITATION,
        types.FinishReason.IMAGE_SAFETY,
        types.FinishReason.IMAGE_PROHIBITED_CONTENT,
    }
)

# 网络错误（SDK 视安装情况使用 httpx 或 httpx2）
_TRANSPORT_ERRORS = (httpx.TransportError, httpx2.TransportError)
_TIMEOUT_ERRORS = (httpx.TimeoutException, httpx2.TimeoutException)


def _default_client() -> Any:
    return genai.Client(http_options=types.HttpOptions(timeout=_TIMEOUT_MS))


def _reason(e: genai_errors.APIError) -> str:
    raw = e.message if isinstance(e.message, str) else ""
    reason = " ".join(raw.split())
    if len(reason) > _MAX_REASON_CHARS:
        reason = reason[:_MAX_REASON_CHARS] + "…"
    return reason


def _api_error_to_vidlens(e: genai_errors.APIError) -> VidLensError:
    reason = _reason(e)
    logger.warning("Gemini API 错误：状态码=%s 状态=%s 原因=%s", e.code, e.status, reason)
    suffix = f"（API 原因：{reason}）" if reason else ""
    code = e.code

    if code in (401, 403) or (code == 400 and "api key" in reason.lower()):
        return VidLensError(
            ErrorCode.LLM_NOT_CONFIGURED,
            "Gemini API key 无效或没有权限，请在 Google AI Studio 检查或重新创建 key，"
            f"更新配置文件中的 GEMINI_API_KEY 并重启服务{suffix}",
        )
    if code == 429:
        return VidLensError(
            ErrorCode.LLM_ERROR,
            f"Gemini 免费额度或调用频率已达上限，请稍后点「重试」，或换一个分析模型{suffix}",
        )
    if isinstance(e, genai_errors.ServerError) or (isinstance(code, int) and code >= 500):
        return VidLensError(
            ErrorCode.LLM_ERROR,
            f"Gemini 服务暂时繁忙或出错（状态码 {code}），请稍后点「重试」{suffix}",
        )
    detail = f"：{reason}" if reason else ""
    return VidLensError(ErrorCode.LLM_ERROR, f"Gemini API 调用失败（状态码 {code}）{detail}")


def _contents(parts: list[TextPart | ImagePart]) -> list[types.Part]:
    contents: list[types.Part] = []
    for part in parts:
        if isinstance(part, TextPart):
            contents.append(types.Part.from_text(text=part.text))
        else:
            contents.append(types.Part.from_bytes(data=part.data, mime_type=part.media_type))
    return contents


class GeminiAnalyzer:
    """调用 Gemini 多模态模型进行视频内容分析，实现 stages.Analyzer 协议。"""

    def __init__(
        self,
        settings: Settings,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._client_factory = client_factory or _default_client

    def analyze(
        self,
        meta: VideoMeta,
        transcript: Transcript,
        frames: list[Frame],
        job_dir: Path,
        *,
        cancel: CancelToken | None = None,
    ) -> VideoAnalysis:
        # 请求发出后无法撤回：中途取消由流水线放弃等待（cancel-analysis design D4）
        if cancel is not None:
            cancel.raise_if_cancelled()
        try:
            client = self._client_factory()
        except ValueError as e:
            # SDK 在没有 key 时抛 ValueError（No API key was provided）
            raise VidLensError(ErrorCode.LLM_NOT_CONFIGURED, _NO_KEY_MSG) from e

        parts = to_prompt_parts(build_user_content(meta, transcript, frames, job_dir))
        config = types.GenerateContentConfig(
            system_instruction=build_system_prompt(),
            response_mime_type="application/json",
            response_json_schema=strict_json_schema(VideoAnalysis),
            max_output_tokens=_MAX_OUTPUT_TOKENS,
        )
        model = self._settings.gemini_model
        logger.info("开始分析：Gemini 模型=%s 截图数=%d", model, len(frames))

        try:
            response = client.models.generate_content(
                model=model, contents=_contents(parts), config=config
            )
        except genai_errors.APIError as e:
            raise _api_error_to_vidlens(e) from e
        except _TIMEOUT_ERRORS as e:
            raise VidLensError(
                ErrorCode.LLM_ERROR, "Gemini 请求超时，请稍后点「重试」，或换一个分析模型"
            ) from e
        except _TRANSPORT_ERRORS as e:
            raise VidLensError(ErrorCode.LLM_ERROR, "网络连接失败，请检查网络后重试") from e

        # 1. 请求被拦截
        feedback = response.prompt_feedback
        if feedback is not None and feedback.block_reason:
            logger.warning("Gemini 拦截请求：%s", feedback.block_reason)
            raise VidLensError(ErrorCode.ANALYSIS_REFUSED, _REFUSED_MSG)

        # 2. 没有候选结果
        candidates = response.candidates or []
        if not candidates:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG)

        # 3. 截断 / 安全终止
        finish = candidates[0].finish_reason
        if finish == types.FinishReason.MAX_TOKENS:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG)
        if finish in _SAFETY_FINISH:
            logger.warning("Gemini 因安全原因终止输出：%s", finish)
            raise VidLensError(ErrorCode.ANALYSIS_REFUSED, _REFUSED_MSG)

        # 4. 解析
        text = response.text
        if not text:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG)
        try:
            result = VideoAnalysis.model_validate_json(text)
        except pydantic.ValidationError as e:
            raise VidLensError(ErrorCode.ANALYSIS_INCOMPLETE, INCOMPLETE_MSG) from e

        logger.info("分析完成：类型=%s 置信度=%.2f", result.video_type, result.confidence)
        return postprocess(result, frames)
