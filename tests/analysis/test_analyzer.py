"""测试 analysis/analyzer.py：ClaudeAnalyzer 行为。

Spec 场景覆盖：
- 产品演示视频：分析结果类型为 project，置信度在 [0,1]
- 内容型结果：含一句话总结、核心观点、要点等字段
- 给出建议：结果包含建议值与理由
- 引用不存在的截图：引用被移除，要点本身保留
- 未配置凭据：LLM_NOT_CONFIGURED，说明提到 ant auth login/ANTHROPIC_API_KEY
- 模型拒答：ANALYSIS_REFUSED
- max_tokens 截断：ANALYSIS_INCOMPLETE
- APIStatusError：LLM_ERROR，附状态码与 request_id
- APIConnectionError：LLM_ERROR
- TypeError 其他消息：原样抛出（不被误捕获）
- 真实 SDK 路径（MockTransport）：结构化结果、截断、拒答、非法 JSON、401、500、429
"""

from __future__ import annotations

import json as json_lib
from pathlib import Path
from typing import Any

import anthropic
import httpx2
import pytest
from PIL import Image

from vidlens.analysis.analyzer import ClaudeAnalyzer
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
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    Frame,
    Platform,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
    VideoMeta,
)

# ── 测试夹具 ────────────────────────────────────────────────────────────────


def _make_settings() -> Settings:
    return Settings(model="claude-opus-5-5", effort="medium")


def _make_meta() -> VideoMeta:
    return VideoMeta(
        url="https://www.youtube.com/watch?v=test123",
        platform=Platform.YOUTUBE,
        title="测试视频",
        uploader="测试用户",
        duration_s=120.0,
    )


def _make_frames(n: int, tmp_path: Path) -> list[Frame]:
    """生成 n 个测试截图帧，使用 Pillow 创建真实 JPEG。"""
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir(exist_ok=True)
    frames = []
    for i in range(n):
        fid = f"F{i + 1:02d}"
        fname = f"{fid}.jpg"
        img = Image.new("RGB", (10, 10), color=(i * 10, 0, 0))
        img.save(frames_dir / fname, format="JPEG")
        frames.append(Frame(id=fid, t=float(i * 10), path=f"frames/{fname}"))
    return frames


def _make_transcript() -> Transcript:
    return Transcript(
        source=TranscriptSource.SUBTITLE,
        language="zh",
        segments=[TranscriptSegment(start=0.0, end=10.0, text="测试内容")],
    )


def _project_analysis() -> ProjectAnalysis:
    return ProjectAnalysis(
        product_summary="这是一个测试产品",
        features=[Feature(name="功能A", description="功能A说明", frame_ids=["F01"])],
        pages=[PageBreakdown(name="首页", description="首页说明", frame_ids=["F01"])],
        interaction_flow=["步骤1", "步骤2"],
        tech_stack=[TechGuess(item="React", evidence="界面使用了React组件")],
        difficulty=Difficulty.MEDIUM,
        difficulty_reason="中等复杂度",
        worth_building="值得做",
        differentiation=["差异化方向1"],
    )


def _content_analysis() -> ContentAnalysis:
    return ContentAnalysis(
        one_liner="这是一个内容型视频",
        core_views=["观点1", "观点2"],
        key_points=[
            KeyPoint(
                title="要点1",
                detail="要点1详情",
                timestamp_s=10.0,
                frame_ids=["F01"],
            )
        ],
        quotes=[Quote(text="金句1", timestamp_s=5.0)],
        audience=["技术人员"],
        worth_deeper="值得深入",
        extensions=["延伸方向1"],
    )


def _make_project_response(confidence: float = 0.9) -> VideoAnalysis:
    return VideoAnalysis(
        video_type=VideoType.PROJECT,
        confidence=confidence,
        type_reason="界面演示明显",
        recommendation=Recommendation.NEW_PROJECT_REFERENCE,
        recommendation_reason="可以参考",
        summary="产品摘要",
        project=_project_analysis(),
        content=None,
    )


def _make_content_response() -> VideoAnalysis:
    return VideoAnalysis(
        video_type=VideoType.CONTENT,
        confidence=0.85,
        type_reason="知识分享类",
        recommendation=Recommendation.CONTENT_SUMMARY,
        recommendation_reason="适合做内容汇总",
        summary="内容摘要",
        project=None,
        content=_content_analysis(),
    )


# ── 假客户端（测试后处理逻辑，不走真实 SDK 请求路径）────────────────────────────


class _FakeTextBlock:
    """假 BetaTextBlock。"""

    type = "text"

    def __init__(self, text: str) -> None:
        self.text = text


class _FakeResponse:
    """模拟 BetaMessage 返回值（create() 返回值）。"""

    def __init__(
        self,
        stop_reason: str = "end_turn",
        video_analysis: VideoAnalysis | None = None,
        raw_text: str | None = None,
    ) -> None:
        self.stop_reason = stop_reason
        # Build content blocks
        if video_analysis is not None:
            self.content: list[Any] = [_FakeTextBlock(video_analysis.model_dump_json())]
        elif raw_text is not None:
            self.content = [_FakeTextBlock(raw_text)]
        else:
            self.content = []


class _FakeBetaMessages:
    """模拟 client.beta.messages。"""

    def __init__(self, response: _FakeResponse | Exception) -> None:
        self._response = response

    def create(self, **kwargs: Any) -> _FakeResponse:
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


class _FakeBeta:
    def __init__(self, response: _FakeResponse | Exception) -> None:
        self.messages = _FakeBetaMessages(response)


class _FakeClient:
    """模拟 anthropic.Anthropic 客户端（不发真实请求）。"""

    def __init__(self, response: _FakeResponse | Exception) -> None:
        self.beta = _FakeBeta(response)


def _analyzer(response: _FakeResponse | Exception) -> ClaudeAnalyzer:
    """创建使用 FakeClient 的分析器。"""
    return ClaudeAnalyzer(
        settings=_make_settings(),
        client_factory=lambda: _FakeClient(response),
    )


# ── 正常场景 ─────────────────────────────────────────────────────────────────


class TestProductDemoVideo:
    def test_project_type_returned(self, tmp_path: Path) -> None:
        """Spec 场景：产品演示视频 → 分析结果类型为 project，置信度在 [0, 1]。"""
        fake = _FakeResponse(video_analysis=_make_project_response(confidence=0.9))
        result = _analyzer(fake).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )

        assert result.video_type == VideoType.PROJECT
        assert 0.0 <= result.confidence <= 1.0

    def test_project_has_project_field(self, tmp_path: Path) -> None:
        """项目型结果应包含 project 字段。"""
        result = _analyzer(_FakeResponse(video_analysis=_make_project_response())).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )
        assert result.project is not None


class TestContentTypeResult:
    def test_content_type_has_all_fields(self, tmp_path: Path) -> None:
        """Spec 场景：内容型结果含一句话总结、核心观点、要点列表、金句、适合人群和延伸方向。"""
        result = _analyzer(_FakeResponse(video_analysis=_make_content_response())).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )

        assert result.video_type == VideoType.CONTENT
        assert result.content is not None
        content = result.content
        assert isinstance(content.one_liner, str)
        assert isinstance(content.core_views, list)
        assert isinstance(content.key_points, list)
        assert isinstance(content.quotes, list)
        assert isinstance(content.audience, list)
        assert isinstance(content.extensions, list)


class TestRecommendation:
    def test_recommendation_present(self, tmp_path: Path) -> None:
        """Spec 场景：给出建议 → 结果中包含建议值与理由。"""
        response = _make_project_response()
        result = _analyzer(_FakeResponse(video_analysis=response)).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )

        assert result.recommendation in (
            Recommendation.NEW_PROJECT_REFERENCE,
            Recommendation.CONTENT_SUMMARY,
        )
        assert isinstance(result.recommendation_reason, str)


class TestInvalidFrameReference:
    def test_invalid_frame_id_removed_point_kept(self, tmp_path: Path) -> None:
        """Spec 场景：模型引用了 F99，但本次只有 F01，F99 应被移除，要点本身保留。"""
        content_with_bad_ref = ContentAnalysis(
            one_liner="摘要",
            core_views=["观点1"],
            key_points=[
                KeyPoint(
                    title="要点1",
                    detail="要点1详情",
                    timestamp_s=5.0,
                    frame_ids=["F99"],  # 不存在的帧
                )
            ],
            quotes=[],
            audience=["技术人员"],
            worth_deeper="值得",
            extensions=[],
        )
        response = VideoAnalysis(
            video_type=VideoType.CONTENT,
            confidence=0.8,
            type_reason="内容型",
            recommendation=Recommendation.CONTENT_SUMMARY,
            recommendation_reason="理由",
            summary="摘要",
            project=None,
            content=content_with_bad_ref,
        )

        frames = _make_frames(1, tmp_path)
        analyzer = _analyzer(_FakeResponse(video_analysis=response))
        result = analyzer.analyze(_make_meta(), _make_transcript(), frames, tmp_path)

        assert result.content is not None
        kp = result.content.key_points[0]
        assert kp.title == "要点1", "要点本身应保留"
        assert "F99" not in kp.frame_ids, "F99 应被移除"

    def test_valid_frame_id_kept(self, tmp_path: Path) -> None:
        """有效的帧 ID 不应被移除。"""
        project_with_valid_ref = _project_analysis()  # 引用了 F01

        response = VideoAnalysis(
            video_type=VideoType.PROJECT,
            confidence=0.9,
            type_reason="项目型",
            recommendation=Recommendation.NEW_PROJECT_REFERENCE,
            recommendation_reason="理由",
            summary="摘要",
            project=project_with_valid_ref,
            content=None,
        )

        frames = _make_frames(1, tmp_path)  # 包含 F01
        analyzer = _analyzer(_FakeResponse(video_analysis=response))
        result = analyzer.analyze(_make_meta(), _make_transcript(), frames, tmp_path)

        assert result.project is not None
        assert "F01" in result.project.features[0].frame_ids


class TestConfidenceClipping:
    @pytest.mark.parametrize(
        "raw_confidence,expected",
        [
            (1.5, 1.0),  # 超出上界
            (-0.2, 0.0),  # 超出下界
            (0.7, 0.7),  # 正常范围
        ],
    )
    def test_confidence_clipped_to_01(
        self, raw_confidence: float, expected: float, tmp_path: Path
    ) -> None:
        """置信度应截断到 [0, 1]。"""
        response = VideoAnalysis(
            video_type=VideoType.PROJECT,
            confidence=raw_confidence,
            type_reason="理由",
            recommendation=Recommendation.NEW_PROJECT_REFERENCE,
            recommendation_reason="理由",
            summary="摘要",
            project=_project_analysis(),
            content=None,
        )
        result = _analyzer(_FakeResponse(video_analysis=response)).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )
        assert result.confidence == pytest.approx(expected)


class TestMissingBranchFill:
    def test_project_type_null_project_gets_empty_struct(self, tmp_path: Path) -> None:
        """video_type=project 但 project 为 null 时，应补齐空结构，不报错。"""
        response = VideoAnalysis(
            video_type=VideoType.PROJECT,
            confidence=0.8,
            type_reason="理由",
            recommendation=Recommendation.NEW_PROJECT_REFERENCE,
            recommendation_reason="理由",
            summary="摘要",
            project=None,  # 应被补齐
            content=None,
        )
        analyzer = _analyzer(_FakeResponse(video_analysis=response))
        result = analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)
        assert result.project is not None

    def test_content_type_null_content_gets_empty_struct(self, tmp_path: Path) -> None:
        """video_type=content 但 content 为 null 时，应补齐空结构，不报错。"""
        response = VideoAnalysis(
            video_type=VideoType.CONTENT,
            confidence=0.8,
            type_reason="理由",
            recommendation=Recommendation.CONTENT_SUMMARY,
            recommendation_reason="理由",
            summary="摘要",
            project=None,
            content=None,  # 应被补齐
        )
        analyzer = _analyzer(_FakeResponse(video_analysis=response))
        result = analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)
        assert result.content is not None


# ── 错误处理场景 ──────────────────────────────────────────────────────────────


class TestCredentialsNotConfigured:
    def test_type_error_becomes_llm_not_configured(self, tmp_path: Path) -> None:
        """Spec 场景：未配置凭据 → LLM_NOT_CONFIGURED，说明提及配置方法。"""

        def factory() -> Any:
            raise TypeError("Could not resolve authentication method")

        analyzer = ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_NOT_CONFIGURED
        message = exc_info.value.message
        assert "ant auth login" in message or "ANTHROPIC_API_KEY" in message

    def test_credentials_error_becomes_llm_not_configured(self, tmp_path: Path) -> None:
        """CredentialsError 应映射为 LLM_NOT_CONFIGURED。"""

        def factory() -> Any:
            raise anthropic.CredentialsError("No credentials found")

        analyzer = ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_NOT_CONFIGURED

    def test_authentication_error_becomes_llm_not_configured(self, tmp_path: Path) -> None:
        """AuthenticationError → LLM_NOT_CONFIGURED。"""
        req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        body = '{"error": {"type": "authentication_error", "message": "Invalid key"}}'
        resp = httpx2.Response(401, request=req, text=body)
        err = anthropic.AuthenticationError(message="Invalid key", response=resp, body=None)

        analyzer = _analyzer(err)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_NOT_CONFIGURED

    def test_permission_denied_becomes_llm_not_configured(self, tmp_path: Path) -> None:
        """PermissionDeniedError → LLM_NOT_CONFIGURED。"""
        req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        body = '{"error": {"type": "permission_error", "message": "No permission"}}'
        resp = httpx2.Response(403, request=req, text=body)
        err = anthropic.PermissionDeniedError(message="No permission", response=resp, body=None)

        analyzer = _analyzer(err)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_NOT_CONFIGURED


class TestModelRefusal:
    def test_refusal_stop_reason_raises_analysis_refused(self, tmp_path: Path) -> None:
        """Spec 场景：模型拒答 → ANALYSIS_REFUSED。"""
        analyzer = _analyzer(_FakeResponse(stop_reason="refusal"))
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.ANALYSIS_REFUSED


class TestMaxTokensTruncation:
    def test_max_tokens_raises_analysis_incomplete(self, tmp_path: Path) -> None:
        """Spec 场景：max_tokens → ANALYSIS_INCOMPLETE，说明可重试。"""
        analyzer = _analyzer(_FakeResponse(stop_reason="max_tokens"))
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.ANALYSIS_INCOMPLETE
        assert "重试" in exc_info.value.message

    def test_no_text_block_raises_analysis_incomplete(self, tmp_path: Path) -> None:
        """content 为空列表（无文本块）→ ANALYSIS_INCOMPLETE。"""
        analyzer = _analyzer(_FakeResponse(stop_reason="end_turn"))
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_invalid_json_raises_analysis_incomplete(self, tmp_path: Path) -> None:
        """文本块不是合法 JSON → pydantic.ValidationError → ANALYSIS_INCOMPLETE。"""
        analyzer = _analyzer(_FakeResponse(stop_reason="end_turn", raw_text="not valid json"))
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.ANALYSIS_INCOMPLETE


class TestAPIStatusError:
    def test_api_status_error_includes_status_code_and_request_id(self, tmp_path: Path) -> None:
        """Spec 场景：APIStatusError → LLM_ERROR，附状态码与 request_id。"""
        req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        resp = httpx2.Response(
            500,
            request=req,
            headers={"request-id": "req_xyz"},
            text='{"error": {"type": "server_error", "message": "Internal server error"}}',
        )
        err = anthropic.APIStatusError(message="Server error", response=resp, body=None)

        analyzer = _analyzer(err)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_ERROR
        assert "500" in exc_info.value.message
        assert "req_xyz" in exc_info.value.message

    def test_other_api_status_error_is_llm_error(self, tmp_path: Path) -> None:
        """其他 APIStatusError 状态码也应映射为 LLM_ERROR。"""
        req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        resp = httpx2.Response(
            429,
            request=req,
            text='{"error": {"type": "rate_limit_error", "message": "Rate limited"}}',
        )
        err = anthropic.RateLimitError(message="Rate limited", response=resp, body=None)

        analyzer = _analyzer(err)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_ERROR


class TestAPIConnectionError:
    def test_connection_error_is_llm_error(self, tmp_path: Path) -> None:
        """Spec 场景：APIConnectionError → LLM_ERROR（网络问题）。"""
        req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
        err = anthropic.APIConnectionError(request=req, message="Connection refused")

        analyzer = _analyzer(err)
        with pytest.raises(VidLensError) as exc_info:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)

        assert exc_info.value.code == ErrorCode.LLM_ERROR
        assert "网络" in exc_info.value.message


class TestTypeErrorHandling:
    def test_type_error_other_message_re_raised(self, tmp_path: Path) -> None:
        """TypeError 消息不含认证关键字时不应被捕获，应原样抛出。"""

        def factory() -> Any:
            raise TypeError("some unrelated programming error")

        analyzer = ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)
        with pytest.raises(TypeError, match="some unrelated programming error"):
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)


# ── 真实 SDK 请求路径（MockTransport）────────────────────────────────────────


def _valid_response_body(video_analysis: VideoAnalysis, stop_reason: str = "end_turn") -> dict:
    """构造 Messages API 返回的 JSON 响应体。"""
    return {
        "id": "msg_test001",
        "type": "message",
        "role": "assistant",
        "content": [{"type": "text", "text": video_analysis.model_dump_json()}],
        "model": "claude-opus-5-5",
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 200},
    }


def _make_analyzer_with_transport(handler: Any) -> ClaudeAnalyzer:
    """使用 httpx2.MockTransport 创建 ClaudeAnalyzer，走真实 SDK 请求路径。"""

    def factory() -> Any:
        return anthropic.Anthropic(
            api_key="test-key-not-real",
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )

    return ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)


class TestRealSDKPath:
    """使用真实 SDK 请求/解析路径（MockTransport）验证各场景。"""

    def test_valid_response_returns_analysis(self, tmp_path: Path) -> None:
        """正常结构化结果：SDK 解析 JSON 文本 → 返回 VideoAnalysis。"""
        analysis = _make_project_response()

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json=_valid_response_body(analysis))

        result = _make_analyzer_with_transport(handler).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )
        assert result.video_type == VideoType.PROJECT

    def test_request_contains_betas_fallbacks_effort_and_image(self, tmp_path: Path) -> None:
        """请求体应包含 betas 头、fallbacks、effort 和图片块。"""
        captured: dict[str, Any] = {}
        analysis = _make_project_response()

        def handler(request: httpx2.Request) -> httpx2.Response:
            captured["headers"] = dict(request.headers)
            captured["body"] = json_lib.loads(request.content)
            return httpx2.Response(200, json=_valid_response_body(analysis))

        _make_analyzer_with_transport(handler).analyze(
            _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
        )

        assert "server-side-fallback-2026-07-01" in captured["headers"].get("anthropic-beta", "")
        body = captured["body"]
        assert body.get("fallbacks") == "default"
        assert body["output_config"]["effort"] == "medium"
        # 验证消息中包含图片块
        all_blocks = [block for msg in body["messages"] for block in (msg.get("content") or [])]
        assert any(b.get("type") == "image" for b in all_blocks), "请求应含图片块"

    def test_max_tokens_raises_incomplete(self, tmp_path: Path) -> None:
        """stop_reason=max_tokens → ANALYSIS_INCOMPLETE（不走到 JSON 解析）。"""
        analysis = _make_project_response()
        body = _valid_response_body(analysis, stop_reason="max_tokens")
        # 截断 JSON 文本，模拟真实截断场景
        body["content"][0]["text"] = analysis.model_dump_json()[:30]

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json=body)

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path
            )
        assert exc_info.value.code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_refusal_stop_reason_raises_analysis_refused(self, tmp_path: Path) -> None:
        """stop_reason=refusal → ANALYSIS_REFUSED（不走到 JSON 解析）。"""
        body = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "I cannot analyze this content."}],
            "model": "claude-opus-5-5",
            "stop_reason": "refusal",
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json=body)

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), [], tmp_path
            )
        assert exc_info.value.code == ErrorCode.ANALYSIS_REFUSED

    def test_valid_stop_reason_but_invalid_json_raises_incomplete(self, tmp_path: Path) -> None:
        """200 且 stop_reason=end_turn 但文本不是合法 JSON → ANALYSIS_INCOMPLETE。"""
        body = {
            "id": "msg_test",
            "type": "message",
            "role": "assistant",
            "content": [{"type": "text", "text": "not valid json at all"}],
            "model": "claude-opus-5-5",
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 100, "output_tokens": 10},
        }

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(200, json=body)

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), [], tmp_path
            )
        assert exc_info.value.code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_401_raises_llm_not_configured(self, tmp_path: Path) -> None:
        """HTTP 401 → AuthenticationError → LLM_NOT_CONFIGURED。"""

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                401,
                json={
                    "type": "error",
                    "error": {"type": "authentication_error", "message": "Invalid API key"},
                },
            )

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), [], tmp_path
            )
        assert exc_info.value.code == ErrorCode.LLM_NOT_CONFIGURED

    def test_500_raises_llm_error_with_status_code(self, tmp_path: Path) -> None:
        """HTTP 500 → APIStatusError → LLM_ERROR，消息含状态码。"""

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                500,
                json={
                    "type": "error",
                    "error": {"type": "api_error", "message": "Internal server error"},
                },
            )

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), [], tmp_path
            )
        assert exc_info.value.code == ErrorCode.LLM_ERROR
        assert "500" in exc_info.value.message

    def test_429_raises_llm_error(self, tmp_path: Path) -> None:
        """HTTP 429 → RateLimitError → LLM_ERROR。"""

        def handler(request: httpx2.Request) -> httpx2.Response:
            return httpx2.Response(
                429,
                json={
                    "type": "error",
                    "error": {"type": "rate_limit_error", "message": "Rate limited"},
                },
            )

        with pytest.raises(VidLensError) as exc_info:
            _make_analyzer_with_transport(handler).analyze(
                _make_meta(), _make_transcript(), [], tmp_path
            )
        assert exc_info.value.code == ErrorCode.LLM_ERROR


# ── API 错误说明（真实 SDK 错误映射：状态码 + error_code → 具体错误类型）──────────


def _error_body(
    error_type: str, message: str, error_code: str | None = None, **details: Any
) -> dict[str, Any]:
    """构造 API 错误响应体，格式与真实返回一致。"""
    error: dict[str, Any] = {"type": error_type, "message": message}
    if error_code is not None:
        error["details"] = {"error_code": error_code, **details}
    return {"type": "error", "error": error}


def _analyze_with_error(
    tmp_path: Path, status: int, body: dict[str, Any], request_id: str = "req_test123"
) -> VidLensError:
    """让 API 返回指定错误，执行分析并返回抛出的 VidLensError。"""

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(status, json=body, headers={"request-id": request_id})

    def factory() -> Any:
        return anthropic.Anthropic(
            api_key="test-key-not-real",
            max_retries=0,  # 429/5xx 不重试，测试不等待
            http_client=httpx2.Client(transport=httpx2.MockTransport(handler)),
        )

    analyzer = ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)
    with pytest.raises(VidLensError) as exc_info:
        analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)
    return exc_info.value


class TestAPIErrorMessages:
    """Spec：API 错误说明写明原因与处理办法，并附请求 ID。"""

    def test_organization_on_hold_explains_and_links_appeal(self, tmp_path: Path) -> None:
        body = _error_body(
            "invalid_request_error",
            "This organization has been disabled.",
            "organization_on_hold",
            appeal_url="https://console.anthropic.com/appeal",
        )
        err = _analyze_with_error(tmp_path, 400, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "停用" in err.message
        assert "https://console.anthropic.com/appeal" in err.message
        assert "ant auth login" in err.message
        assert "req_test123" in err.message
        assert "状态码 400" not in err.message  # 不再只给状态码
        assert "This organization has been disabled." in err.message  # 附 API 原文

    def test_categorized_error_reason_is_truncated(self, tmp_path: Path) -> None:
        body = _error_body("rate_limit_error", "y" * 2000)
        err = _analyze_with_error(tmp_path, 429, body)
        assert "y" * 300 in err.message
        assert "y" * 301 not in err.message

    def test_organization_on_hold_without_appeal_url(self, tmp_path: Path) -> None:
        body = _error_body("invalid_request_error", "disabled", "organization_on_hold")
        err = _analyze_with_error(tmp_path, 400, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "停用" in err.message
        assert "None" not in err.message

    def test_authentication_error_says_invalid_or_expired(self, tmp_path: Path) -> None:
        body = _error_body("authentication_error", "invalid x-api-key")
        err = _analyze_with_error(tmp_path, 401, body)
        assert err.code == ErrorCode.LLM_NOT_CONFIGURED
        assert "过期" in err.message
        assert "ant auth login" in err.message
        assert "ANTHROPIC_API_KEY" in err.message
        assert "req_test123" in err.message

    def test_permission_denied_includes_api_reason(self, tmp_path: Path) -> None:
        body = _error_body("permission_error", "Your key does not have access to this model")
        err = _analyze_with_error(tmp_path, 403, body)
        assert err.code == ErrorCode.LLM_NOT_CONFIGURED
        assert "权限" in err.message
        assert "Your key does not have access to this model" in err.message

    def test_payment_required_points_to_billing(self, tmp_path: Path) -> None:
        body = _error_body("billing_error", "Payment required")
        err = _analyze_with_error(tmp_path, 402, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "余额" in err.message
        assert "Console" in err.message

    def test_spend_limit_429_points_to_billing_not_rate_limit(self, tmp_path: Path) -> None:
        body = _error_body(
            "rate_limit_error", "Spend limit reached", "enforced_spend_limit_reached"
        )
        err = _analyze_with_error(tmp_path, 429, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "消费上限" in err.message
        assert "速率" not in err.message

    def test_rate_limit_says_retry_later(self, tmp_path: Path) -> None:
        body = _error_body("rate_limit_error", "Rate limited")
        err = _analyze_with_error(tmp_path, 429, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "速率" in err.message
        assert "稍后" in err.message
        assert "req_test123" in err.message

    def test_overloaded_says_busy_retry_later(self, tmp_path: Path) -> None:
        body = _error_body("overloaded_error", "Overloaded")
        err = _analyze_with_error(tmp_path, 529, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "繁忙" in err.message
        assert "稍后" in err.message

    def test_other_error_includes_status_reason_and_request_id(self, tmp_path: Path) -> None:
        body = _error_body("invalid_request_error", "messages.0: something specific is wrong")
        err = _analyze_with_error(tmp_path, 400, body)
        assert err.code == ErrorCode.LLM_ERROR
        assert "400" in err.message
        assert "messages.0: something specific is wrong" in err.message
        assert "req_test123" in err.message

    def test_long_api_reason_is_truncated(self, tmp_path: Path) -> None:
        body = _error_body("invalid_request_error", "x" * 2000)
        err = _analyze_with_error(tmp_path, 400, body)
        assert "x" * 300 in err.message
        assert "x" * 301 not in err.message
        assert len(err.message) < 450

    def test_api_error_is_logged_with_code_and_request_id(
        self, tmp_path: Path, caplog: pytest.LogCaptureFixture
    ) -> None:
        body = _error_body("invalid_request_error", "disabled", "organization_on_hold")
        with caplog.at_level("WARNING", logger="vidlens.analysis.analyzer"):
            _analyze_with_error(tmp_path, 400, body, request_id="req_logged")
        text = caplog.text
        assert "organization_on_hold" in text
        assert "req_logged" in text
        assert "400" in text


class TestCancel:
    """cancel-analysis：已取消时不发请求；未取消时行为不变。"""

    def test_cancelled_before_request(self, tmp_path: Path) -> None:
        from vidlens.errors import JobCancelled
        from vidlens.models import CancelToken

        created: list[object] = []

        def factory() -> object:
            created.append(1)
            return _FakeClient(_FakeResponse(video_analysis=_make_content_response()))

        analyzer = ClaudeAnalyzer(settings=_make_settings(), client_factory=factory)
        token = CancelToken()
        token.cancel()
        with pytest.raises(JobCancelled):
            analyzer.analyze(
                _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path, cancel=token
            )
        assert created == [], "已取消时不应创建客户端或发请求"

    def test_not_cancelled_runs(self, tmp_path: Path) -> None:
        from vidlens.models import CancelToken

        analyzer = _analyzer(_FakeResponse(video_analysis=_make_content_response()))
        out = analyzer.analyze(
            _make_meta(),
            _make_transcript(),
            _make_frames(1, tmp_path),
            tmp_path,
            cancel=CancelToken(),
        )
        assert out.summary
