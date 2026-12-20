"""测试 media/transcribe.py 的 MediaTranscriber 类。

spec 场景对照：
- 使用字幕 (transcription/使用字幕)
- 字幕清理 (transcription/字幕清理) — 通过 parse_vtt 间接覆盖
- 无字幕视频 (transcription/无字幕视频)
- 无语音 (transcription/无语音)
- 识别中取消 (transcription/识别中取消)
- 批量识别保留句级时间戳 (transcription/批量识别保留句级时间戳) — 断言调用参数与真实路径的包装
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from vidlens.config import Settings
from vidlens.errors import JobCancelled, VidLensError
from vidlens.media.transcribe import _ASR_OPTIONS, MediaTranscriber, _model_cache
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    TranscriptSource,
)

FIXTURES = Path(__file__).parent / "fixtures"


# ---------------------------------------------------------------------------
# 辅助：假 WhisperModel
# ---------------------------------------------------------------------------


class _FakeSegment:
    def __init__(self, start: float, end: float, text: str) -> None:
        self.start = start
        self.end = end
        self.text = text


class _FakeInfo:
    def __init__(self, language: str = "en", duration: float = 10.0) -> None:
        self.language = language
        self.duration = duration


class _FakeWhisperModel:
    """注入用的假 WhisperModel，可配置返回的分段列表。"""

    def __init__(
        self, segments: list[_FakeSegment], language: str = "en", duration: float = 10.0
    ) -> None:
        self._segments = segments
        self._language = language
        self._duration = duration
        self.calls: list[dict[str, Any]] = []

    def transcribe(self, path: str, **kwargs: Any) -> tuple[list[_FakeSegment], _FakeInfo]:
        self.calls.append(kwargs)
        return self._segments, _FakeInfo(language=self._language, duration=self._duration)


class _CancellingWhisperModel:
    """迭代到第 n 段时模拟取消信号的假模型。"""

    def __init__(self, segments: list[_FakeSegment], cancel_after: int) -> None:
        self._segments = segments
        self._cancel_after = cancel_after

    def transcribe(self, path: str, **kwargs: Any) -> tuple[Any, _FakeInfo]:
        return self._segments, _FakeInfo()


def _make_media(
    video_path: Path,
    subtitle_paths: list[Path] | None = None,
) -> DownloadedMedia:
    return DownloadedMedia(
        video_path=video_path,
        subtitle_paths=subtitle_paths or [],
    )


def _noop_progress(frac: float, msg: str) -> None:
    pass


def _has_audio_true(_: Path) -> bool:
    return True


def _has_audio_false(_: Path) -> bool:
    return False


@pytest.fixture(autouse=True)
def clear_model_cache() -> None:
    """每个测试前清空全局模型缓存，防止跨测试污染。"""
    _model_cache.clear()


# ---------------------------------------------------------------------------
# 场景：使用字幕
# ---------------------------------------------------------------------------


class TestSubtitleTranscription:
    """字幕优先逻辑。"""

    def test_subtitle_used_when_present(self, tmp_path: Path) -> None:
        """使用字幕：存在字幕时返回 source=subtitle，不调用 whisper。"""
        sub = tmp_path / "video.en.vtt"
        sub.write_text((FIXTURES / "sample_clean.vtt").read_text())
        media = _make_media(tmp_path / "video.mp4", [sub])

        called: list[str] = []

        def factory(name: str) -> Any:
            called.append(name)
            return _FakeWhisperModel([])

        t = MediaTranscriber(Settings(), model_factory=factory)
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.source == TranscriptSource.SUBTITLE
        assert called == [], "字幕存在时不应加载 whisper"

    def test_subtitle_language_extracted(self, tmp_path: Path) -> None:
        """使用字幕：从文件名 video.zh-Hans.vtt 提取语言代码。"""
        sub = tmp_path / "video.zh-Hans.vtt"
        sub.write_text((FIXTURES / "sample_clean.vtt").read_text())
        media = _make_media(tmp_path / "video.mp4", [sub])

        t = MediaTranscriber(Settings())
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.language == "zh-Hans"

    def test_subtitle_segments_parsed(self, tmp_path: Path) -> None:
        """使用字幕：字幕分段正确解析。"""
        sub = tmp_path / "video.en.vtt"
        sub.write_text((FIXTURES / "sample_clean.vtt").read_text())
        media = _make_media(tmp_path / "video.mp4", [sub])

        t = MediaTranscriber(Settings())
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert len(result.segments) == 3
        assert result.segments[0].text == "Hello, welcome to this video."

    def test_first_non_empty_subtitle_used(self, tmp_path: Path) -> None:
        """使用字幕：取第一个解析结果非空的字幕文件。"""
        sub1 = tmp_path / "video.en.vtt"
        sub1.write_text("WEBVTT\n\n")  # 空
        sub2 = tmp_path / "video.zh-Hans.vtt"
        sub2.write_text((FIXTURES / "sample_clean.vtt").read_text())
        media = _make_media(tmp_path / "video.mp4", [sub1, sub2])

        t = MediaTranscriber(Settings())
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.language == "zh-Hans"

    def test_subtitle_fallback_to_asr_when_all_empty(self, tmp_path: Path) -> None:
        """使用字幕：所有字幕文件均为空时降级到 ASR。"""
        sub = tmp_path / "video.en.vtt"
        sub.write_text("WEBVTT\n\n")
        media = _make_media(tmp_path / "video.mp4", [sub])

        fake_model = _FakeWhisperModel(
            [_FakeSegment(0.0, 1.0, "Hello")],
            language="en",
        )
        t = MediaTranscriber(
            Settings(), model_factory=lambda _: fake_model, audio_probe=_has_audio_true
        )
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.source == TranscriptSource.ASR


# ---------------------------------------------------------------------------
# 场景：无字幕视频
# ---------------------------------------------------------------------------


class TestAsrTranscription:
    """无字幕时使用 faster-whisper 语音识别。"""

    def test_asr_used_when_no_subtitles(self, tmp_path: Path) -> None:
        """无字幕视频：无字幕时运行 ASR，来源为 asr。"""
        media = _make_media(tmp_path / "video.mp4")
        fake_model = _FakeWhisperModel(
            [_FakeSegment(0.0, 2.0, "Hello world")],
            language="en",
        )
        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: fake_model,
            audio_probe=_has_audio_true,
        )
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.source == TranscriptSource.ASR
        assert result.language == "en"
        assert len(result.segments) == 1
        assert result.segments[0].text == "Hello world"

    def test_asr_language_detected(self, tmp_path: Path) -> None:
        """无字幕视频：记录检测到的语言代码。"""
        media = _make_media(tmp_path / "video.mp4")
        fake_model = _FakeWhisperModel(
            [_FakeSegment(0.0, 1.0, "你好")],
            language="zh",
        )
        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: fake_model,
            audio_probe=_has_audio_true,
        )
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.language == "zh"

    def test_model_lazily_loaded_and_cached(self, tmp_path: Path) -> None:
        """无字幕视频：同一 model 名只加载一次（缓存）。"""
        # 清除全局缓存
        _model_cache.clear()
        load_count = [0]

        def factory(name: str) -> Any:
            load_count[0] += 1
            return _FakeWhisperModel([], language="en")

        settings = Settings(whisper_model="tiny_test_unique_name")
        t = MediaTranscriber(settings, model_factory=factory, audio_probe=_has_audio_true)
        media = _make_media(tmp_path / "video.mp4")

        t.transcribe(media, _noop_progress, CancelToken())
        t.transcribe(media, _noop_progress, CancelToken())

        assert load_count[0] == 1, "模型应只加载一次"
        _model_cache.pop("tiny_test_unique_name", None)

    def test_progress_reported_during_asr(self, tmp_path: Path) -> None:
        """无字幕视频：ASR 识别时上报进度。"""
        media = _make_media(tmp_path / "video.mp4")
        segments = [
            _FakeSegment(0.0, 2.0, "First"),
            _FakeSegment(2.0, 5.0, "Second"),
        ]
        fake_model = _FakeWhisperModel(segments, duration=10.0)
        fractions: list[float] = []

        def capture_progress(frac: float, msg: str) -> None:
            fractions.append(frac)

        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: fake_model,
            audio_probe=_has_audio_true,
        )
        t.transcribe(media, capture_progress, CancelToken())

        assert len(fractions) >= 1

    def test_whisper_error_raises_transcribe_failed(self, tmp_path: Path) -> None:
        """无字幕视频：whisper 内部异常映射为 TRANSCRIBE_FAILED。"""
        media = _make_media(tmp_path / "video.mp4")

        class _BrokenModel:
            def transcribe(self, *a: Any, **kw: Any) -> Any:
                raise RuntimeError("broken")

        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: _BrokenModel(),
            audio_probe=_has_audio_true,
        )
        with pytest.raises(VidLensError) as exc_info:
            t.transcribe(media, _noop_progress, CancelToken())
        assert exc_info.value.code.value == "TRANSCRIBE_FAILED"


# ---------------------------------------------------------------------------
# 场景：无语音
# ---------------------------------------------------------------------------


class TestNoAudio:
    """无音轨或识别结果为空时返回 source=none。"""

    def test_no_audio_track(self, tmp_path: Path) -> None:
        """无语音：无音轨时返回 source=none，不运行 ASR。"""
        media = _make_media(tmp_path / "video.mp4")
        called: list[str] = []

        def factory(name: str) -> Any:
            called.append(name)
            return _FakeWhisperModel([])

        t = MediaTranscriber(Settings(), model_factory=factory, audio_probe=_has_audio_false)
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.source == TranscriptSource.NONE
        assert called == [], "无音轨时不应加载 whisper"

    def test_empty_asr_result(self, tmp_path: Path) -> None:
        """无语音：ASR 返回空列表时返回 source=none。"""
        media = _make_media(tmp_path / "video.mp4")
        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: _FakeWhisperModel([]),
            audio_probe=_has_audio_true,
        )
        result = t.transcribe(media, _noop_progress, CancelToken())

        assert result.source == TranscriptSource.NONE
        assert result.segments == []


# ---------------------------------------------------------------------------
# 场景：识别中取消
# ---------------------------------------------------------------------------


class TestCancellation:
    """用户在转写阶段取消任务。"""

    def test_cancel_during_asr(self, tmp_path: Path) -> None:
        """识别中取消：迭代分段时检查取消，取消时抛 JobCancelled。"""
        cancel = CancelToken()
        media = _make_media(tmp_path / "video.mp4")
        segments = [
            _FakeSegment(0.0, 1.0, "First"),
            _FakeSegment(1.0, 2.0, "Second"),
        ]

        seen: list[int] = []

        class _CancelOnSecond:
            def transcribe(self, path: str, **kwargs: Any) -> Any:
                def gen() -> Any:
                    for i, seg in enumerate(segments):
                        seen.append(i)
                        if i == 0:
                            cancel.cancel()
                        yield seg

                return gen(), _FakeInfo()

        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: _CancelOnSecond(),
            audio_probe=_has_audio_true,
        )
        with pytest.raises(JobCancelled):
            t.transcribe(media, _noop_progress, cancel)

    def test_job_cancelled_propagated(self, tmp_path: Path) -> None:
        """识别中取消：JobCancelled 原样向上抛出（不包装为 VidLensError）。"""
        cancel = CancelToken()
        cancel.cancel()
        media = _make_media(tmp_path / "video.mp4")

        class _YieldsOne:
            def transcribe(self, path: str, **kwargs: Any) -> Any:
                return iter([_FakeSegment(0.0, 1.0, "hi")]), _FakeInfo()

        t = MediaTranscriber(
            Settings(),
            model_factory=lambda _: _YieldsOne(),
            audio_probe=_has_audio_true,
        )
        with pytest.raises(JobCancelled):
            t.transcribe(media, _noop_progress, cancel)


# ---------------------------------------------------------------------------
# 场景：批量识别保留句级时间戳（speed-up-transcription）
# ---------------------------------------------------------------------------


class TestBatchedAsr:
    def test_asr_call_options(self, tmp_path: Path) -> None:
        """人声检测 + 每批 8 段 + 贪心解码 + 句级时间戳。"""
        fake = _FakeWhisperModel([_FakeSegment(0.0, 2.0, "你好")])
        t = MediaTranscriber(Settings(), model_factory=lambda _: fake, audio_probe=_has_audio_true)
        t.transcribe(_make_media(tmp_path / "video.mp4"), _noop_progress, CancelToken())
        assert fake.calls == [
            {"vad_filter": True, "batch_size": 8, "beam_size": 1, "without_timestamps": False}
        ]

    def test_real_path_wraps_model_in_batched_pipeline(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """未注入工厂时：WhisperModel(int8) 被 BatchedInferencePipeline 包装并缓存。"""
        import faster_whisper

        created: list[tuple[str, dict[str, Any]]] = []
        inner = _FakeWhisperModel([_FakeSegment(0.0, 2.0, "hello")])

        class _Model:
            def __init__(self, name: str, **kw: Any) -> None:
                created.append((name, kw))

        class _Pipeline:
            def __init__(self, model: Any) -> None:
                assert isinstance(model, _Model)

            def transcribe(self, path: str, **kwargs: Any) -> Any:
                return inner.transcribe(path, **kwargs)

        monkeypatch.setattr(faster_whisper, "WhisperModel", _Model)
        monkeypatch.setattr(faster_whisper, "BatchedInferencePipeline", _Pipeline)
        t = MediaTranscriber(Settings(whisper_model="small"), audio_probe=_has_audio_true)
        media = _make_media(tmp_path / "video.mp4")
        first = t.transcribe(media, _noop_progress, CancelToken())
        t.transcribe(media, _noop_progress, CancelToken())

        assert first.source == TranscriptSource.ASR
        assert created == [("small", {"device": "auto", "compute_type": "int8"})], "模型只加载一次"
        assert inner.calls == [_ASR_OPTIONS, _ASR_OPTIONS]


# ---------------------------------------------------------------------------
# 场景：中文统一为简体（simplified-chinese-transcript）
# ---------------------------------------------------------------------------


class TestSimplifiedChinese:
    def test_asr_traditional_converted(self, tmp_path: Path) -> None:
        """Scenario: 语音识别输出繁体 —— 分段转简体，语言仍为 zh。"""
        fake = _FakeWhisperModel(
            [_FakeSegment(0.0, 2.0, "你要設定好你自己的感覺跟目標")], language="zh"
        )
        t = MediaTranscriber(Settings(), model_factory=lambda _: fake, audio_probe=_has_audio_true)
        result = t.transcribe(_make_media(tmp_path / "video.mp4"), _noop_progress, CancelToken())
        assert result.language == "zh"
        assert [s.text for s in result.segments] == ["你要设定好你自己的感觉跟目标"]

    def test_traditional_subtitle_converted(self, tmp_path: Path) -> None:
        """Scenario: 繁体字幕 —— 来源 subtitle，分段为简体，语言记录 zh-Hant。"""
        sub = tmp_path / "video.zh-Hant.vtt"
        sub.write_text(
            "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n這裡是臺北的軟體公司\n",
            encoding="utf-8",
        )
        t = MediaTranscriber(Settings())
        result = t.transcribe(
            _make_media(tmp_path / "video.mp4", [sub]), _noop_progress, CancelToken()
        )
        assert result.source == TranscriptSource.SUBTITLE
        assert result.language == "zh-Hant"
        assert [s.text for s in result.segments] == ["这里是台北的软体公司"]

    def test_non_chinese_unchanged(self, tmp_path: Path) -> None:
        """Scenario: 非中文不转换"""
        fake = _FakeWhisperModel([_FakeSegment(0.0, 2.0, "Taipei 臺北 trip")], language="en")
        t = MediaTranscriber(Settings(), model_factory=lambda _: fake, audio_probe=_has_audio_true)
        result = t.transcribe(_make_media(tmp_path / "video.mp4"), _noop_progress, CancelToken())
        assert [s.text for s in result.segments] == ["Taipei 臺北 trip"]
