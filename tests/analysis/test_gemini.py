"""测试 analysis/gemini.py：GeminiAnalyzer（注入假 client，不联网）。

Spec 场景覆盖（content-analysis「Gemini 分析」）：
- 构造 Gemini 请求：3 张截图、标注、转写、JSON 输出与结构
- 没有 Gemini key / key 无效 → LLM_NOT_CONFIGURED
- 免费额度用完（429）→ LLM_ERROR
- Gemini 拦截内容 → ANALYSIS_REFUSED
- 输出被截断或不合结构 → ANALYSIS_INCOMPLETE
- 各模型结果同样校验
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from google.genai import errors as genai_errors
from google.genai import types

from tests.analysis.test_analyzer import (
    _make_content_response,
    _make_frames,
    _make_meta,
    _make_transcript,
)
from vidlens.analysis.gemini import GeminiAnalyzer
from vidlens.analysis_schema import VideoAnalysis
from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError


def _response(
    text: str | None = None,
    finish: str = "STOP",
    block: str | None = None,
    no_candidates: bool = False,
) -> types.GenerateContentResponse:
    data: dict[str, Any] = {}
    if block:
        data["prompt_feedback"] = {"block_reason": block}
    if not no_candidates and not block:
        parts = [{"text": text}] if text is not None else []
        data["candidates"] = [
            {"content": {"role": "model", "parts": parts}, "finish_reason": finish}
        ]
    return types.GenerateContentResponse.model_validate(data)


class _Models:
    def __init__(self, result: types.GenerateContentResponse | BaseException) -> None:
        self.result = result
        self.calls: list[dict[str, Any]] = []

    def generate_content(self, **kwargs: Any) -> types.GenerateContentResponse:
        self.calls.append(kwargs)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class _Client:
    def __init__(self, result: types.GenerateContentResponse | BaseException) -> None:
        self.models = _Models(result)


def _ok() -> types.GenerateContentResponse:
    return _response(_make_content_response().model_dump_json())


def _run(
    tmp_path: Path,
    result: types.GenerateContentResponse | BaseException,
    n_frames: int = 3,
) -> tuple[VideoAnalysis, _Client]:
    client = _Client(result)
    analyzer = GeminiAnalyzer(Settings(gemini_model="gemini-test"), client_factory=lambda: client)
    out = analyzer.analyze(
        _make_meta(), _make_transcript(), _make_frames(n_frames, tmp_path), tmp_path
    )
    return out, client


def _fail(tmp_path: Path, result: types.GenerateContentResponse | BaseException) -> VidLensError:
    with pytest.raises(VidLensError) as ei:
        _run(tmp_path, result)
    return ei.value


def _client_error(code: int, message: str, status: str = "X") -> genai_errors.ClientError:
    return genai_errors.ClientError(
        code, {"error": {"code": code, "message": message, "status": status}}
    )


class TestRequest:
    def test_request_content(self, tmp_path: Path) -> None:
        """Scenario: 构造 Gemini 请求"""
        _, client = _run(tmp_path, _ok(), n_frames=3)
        call = client.models.calls[0]
        assert call["model"] == "gemini-test"
        parts: list[types.Part] = call["contents"]
        images = [p for p in parts if p.inline_data is not None]
        texts = [p.text for p in parts if p.text is not None]
        assert len(images) == 3
        assert images[0].inline_data is not None
        assert images[0].inline_data.mime_type == "image/jpeg"
        assert images[0].inline_data.data == (tmp_path / "frames" / "F01.jpg").read_bytes()
        # 每张图片前一个「编号 @ 时间」标注
        idx = parts.index(images[0])
        assert parts[idx - 1].text == "[F01 @ 00:00]"
        assert any("测试内容" in t for t in texts)
        config: types.GenerateContentConfig = call["config"]
        assert config.response_mime_type == "application/json"
        assert isinstance(config.response_json_schema, dict)
        assert config.response_json_schema["additionalProperties"] is False
        assert "视频内容分析师" in str(config.system_instruction)

    def test_success_and_postprocess(self, tmp_path: Path) -> None:
        """Scenario: 各模型结果同样校验：F99 被移除"""
        data = json.loads(_make_content_response().model_dump_json())
        data["content"]["key_points"][0]["frame_ids"] = ["F01", "F99"]
        result, _ = _run(tmp_path, _response(json.dumps(data)))
        assert result.content is not None
        assert result.content.key_points[0].frame_ids == ["F01"]


class TestFailures:
    def test_no_key(self, tmp_path: Path) -> None:
        """Scenario: 没有 Gemini key"""

        def factory() -> Any:
            raise ValueError("No API key was provided.")

        analyzer = GeminiAnalyzer(Settings(), client_factory=factory)
        with pytest.raises(VidLensError) as ei:
            analyzer.analyze(_make_meta(), _make_transcript(), [], tmp_path)
        assert ei.value.code == ErrorCode.LLM_NOT_CONFIGURED
        assert "GEMINI_API_KEY" in ei.value.message
        assert "AI Studio" in ei.value.message

    def test_default_client_without_key(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """真实 SDK：环境里没有 key → LLM_NOT_CONFIGURED（不发请求）"""
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        with pytest.raises(VidLensError) as ei:
            GeminiAnalyzer(Settings()).analyze(_make_meta(), _make_transcript(), [], tmp_path)
        assert ei.value.code == ErrorCode.LLM_NOT_CONFIGURED

    def test_invalid_key(self, tmp_path: Path) -> None:
        """Scenario: Gemini key 无效（400 且原因含 API key）"""
        err = _fail(tmp_path, _client_error(400, "API key not valid. Please pass a valid API key."))
        assert err.code == ErrorCode.LLM_NOT_CONFIGURED
        assert "key 无效" in err.message

    @pytest.mark.parametrize("code", [401, 403])
    def test_permission(self, tmp_path: Path, code: int) -> None:
        assert _fail(tmp_path, _client_error(code, "denied")).code == ErrorCode.LLM_NOT_CONFIGURED

    def test_quota(self, tmp_path: Path) -> None:
        """Scenario: 免费额度用完"""
        err = _fail(tmp_path, _client_error(429, "Resource exhausted", "RESOURCE_EXHAUSTED"))
        assert err.code == ErrorCode.LLM_ERROR
        assert "免费额度" in err.message
        assert "换一个分析模型" in err.message

    def test_server_error(self, tmp_path: Path) -> None:
        err = _fail(tmp_path, genai_errors.ServerError(503, {"error": {"message": "overloaded"}}))
        assert err.code == ErrorCode.LLM_ERROR
        assert "503" in err.message

    def test_other_client_error(self, tmp_path: Path) -> None:
        err = _fail(tmp_path, _client_error(404, "model not found"))
        assert err.code == ErrorCode.LLM_ERROR
        assert "404" in err.message and "model not found" in err.message

    def test_timeout(self, tmp_path: Path) -> None:
        err = _fail(tmp_path, httpx.ReadTimeout("slow"))
        assert err.code == ErrorCode.LLM_ERROR
        assert "超时" in err.message

    def test_network(self, tmp_path: Path) -> None:
        err = _fail(tmp_path, httpx.ConnectError("down"))
        assert err.code == ErrorCode.LLM_ERROR
        assert "网络" in err.message

    def test_blocked_prompt(self, tmp_path: Path) -> None:
        """Scenario: Gemini 拦截内容（请求被拦截）"""
        assert _fail(tmp_path, _response(block="SAFETY")).code == ErrorCode.ANALYSIS_REFUSED

    def test_safety_finish(self, tmp_path: Path) -> None:
        """Scenario: Gemini 拦截内容（因安全原因终止输出）"""
        err = _fail(tmp_path, _response("{", finish="PROHIBITED_CONTENT"))
        assert err.code == ErrorCode.ANALYSIS_REFUSED

    def test_max_tokens(self, tmp_path: Path) -> None:
        """Scenario: Gemini 输出被截断"""
        err = _fail(tmp_path, _response('{"video_type":', finish="MAX_TOKENS"))
        assert err.code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_invalid_json(self, tmp_path: Path) -> None:
        """Scenario: Gemini 输出不合结构"""
        assert _fail(tmp_path, _response('{"x": 1}')).code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_no_candidates(self, tmp_path: Path) -> None:
        err = _fail(tmp_path, _response(no_candidates=True))
        assert err.code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_empty_text(self, tmp_path: Path) -> None:
        assert _fail(tmp_path, _response(None)).code == ErrorCode.ANALYSIS_INCOMPLETE

    def test_key_not_in_message(self, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
        """Scenario: key 不进日志：错误说明与日志只含状态码和原因"""
        err = _fail(tmp_path, _client_error(429, "quota"))
        assert "AIza" not in err.message
        assert all("AIza" not in r.getMessage() for r in caplog.records)


class TestCancel:
    """cancel-analysis：已取消时不发请求；未取消时行为不变。"""

    def test_cancelled_before_request(self, tmp_path: Path) -> None:
        from vidlens.errors import JobCancelled
        from vidlens.models import CancelToken

        client = _Client(_ok())
        analyzer = GeminiAnalyzer(Settings(), client_factory=lambda: client)
        token = CancelToken()
        token.cancel()
        with pytest.raises(JobCancelled):
            analyzer.analyze(
                _make_meta(), _make_transcript(), _make_frames(1, tmp_path), tmp_path, cancel=token
            )
        assert client.models.calls == []

    def test_not_cancelled_runs(self, tmp_path: Path) -> None:
        from vidlens.models import CancelToken

        client = _Client(_ok())
        analyzer = GeminiAnalyzer(Settings(), client_factory=lambda: client)
        out = analyzer.analyze(
            _make_meta(),
            _make_transcript(),
            _make_frames(1, tmp_path),
            tmp_path,
            cancel=CancelToken(),
        )
        assert out.summary
        assert len(client.models.calls) == 1
