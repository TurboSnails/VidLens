"""语音转写：字幕优先，无字幕时使用 faster-whisper。

``MediaTranscriber`` 实现 ``stages.Transcriber``。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.media.chinese import is_chinese, to_simplified
from vidlens.media.subtitles import parse_vtt
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    ProgressCallback,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
)

# 模型缓存：{ model_name: BatchedInferencePipeline }
_model_cache: dict[str, Any] = {}

# 批量识别参数（speed-up-transcription）：Apple M4 上 12.5 分钟中文音频由 247 秒降到约 38 秒。
# 一批识别完成前无法中断，批越大取消越慢（每批 8 段时最长约 13 秒）。
# 与逐段模式的差别（faster-whisper 1.2.1 批量模式）：不带上文提示
# （condition_on_previous_text 固定为 False）、不做温度回退，compression_ratio /
# log_prob / no_speech 等质量阈值不生效。抑制幻觉只靠人声检测（vad_filter）。
_ASR_OPTIONS: dict[str, Any] = {
    "vad_filter": True,  # 先切出有声片段，避免静音段幻觉
    "batch_size": 8,
    "beam_size": 1,  # 贪心解码：与 beam 5 的文字差异约 1%，快约 25%
    # 批量模式默认 True：每个有声片段只出一段、没有句内时间戳；False 时按时间戳拆成句子
    "without_timestamps": False,
}
_model_lock = threading.Lock()


def _extract_language_from_vtt_path(path: Path) -> str | None:
    """从 video.<lang>.vtt 中提取语言代码，例如 "zh-Hans" 或 "en"。"""
    name = path.stem  # e.g. "video.zh-Hans" or "video.en"
    parts = name.split(".", 1)
    if len(parts) == 2:
        return parts[1]
    return None


def _simplify(transcript: Transcript) -> Transcript:
    """中文转写的每段文本转为简体字形；语言代码保持来源语言（simplified-chinese-transcript）。"""
    if not is_chinese(transcript.language):
        return transcript
    segments = [
        seg.model_copy(update={"text": to_simplified(seg.text)}) for seg in transcript.segments
    ]
    return transcript.model_copy(update={"segments": segments})


class MediaTranscriber:
    """实现 ``stages.Transcriber``。

    参数
    ----
    settings:
        运行配置（用到 ``whisper_model``）。
    model_factory:
        可选的识别器工厂，签名 ``(model_name: str) -> 识别器``，识别器提供与
        ``faster_whisper.BatchedInferencePipeline.transcribe`` 相同的调用方式；
        单元测试注入假实现，None 时使用真实 faster-whisper（批量推理）。
    audio_probe:
        可选的音轨检测函数，签名 ``(path: Path) -> bool``；
        None 时使用 ``media.ffmpeg.has_audio``。
    """

    def __init__(
        self,
        settings: Settings,
        model_factory: Callable[[str], Any] | None = None,
        audio_probe: Callable[[Path], bool] | None = None,
    ) -> None:
        self._settings = settings
        self._model_factory = model_factory
        self._audio_probe = audio_probe

    # ------------------------------------------------------------------
    # stages.Transcriber Protocol 实现
    # ------------------------------------------------------------------

    def transcribe(
        self,
        media: DownloadedMedia,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> Transcript:
        """字幕优先；无字幕时语音识别；无语音时返回空转写。中文统一为简体。"""
        # 1. 尝试字幕
        subtitle_result = self._try_subtitles(media)
        if subtitle_result is not None:
            return _simplify(subtitle_result)

        # 2. 检查音轨
        audio_check = self._audio_probe or self._default_audio_probe
        if not audio_check(media.video_path):
            return Transcript(source=TranscriptSource.NONE)

        # 3. 语音识别
        return _simplify(self._run_asr(media.video_path, progress, cancel))

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _try_subtitles(self, media: DownloadedMedia) -> Transcript | None:
        """遍历 subtitle_paths，返回第一个非空解析结果；无则返回 None。"""
        for sub_path in media.subtitle_paths:
            try:
                text = sub_path.read_text(encoding="utf-8")
            except OSError:
                continue
            segments = parse_vtt(text)
            if segments:
                lang = _extract_language_from_vtt_path(sub_path)
                return Transcript(
                    source=TranscriptSource.SUBTITLE,
                    language=lang,
                    segments=segments,
                )
        return None

    @staticmethod
    def _default_audio_probe(path: Path) -> bool:
        from vidlens.media.ffmpeg import has_audio

        return has_audio(path)

    def _get_model(self, progress: ProgressCallback) -> Any:
        """懒加载并缓存识别器（线程安全）。"""
        model_name = self._settings.whisper_model
        with _model_lock:
            if model_name not in _model_cache:
                progress(0, "首次运行需下载语音模型，请稍候…")
                if self._model_factory is not None:
                    model = self._model_factory(model_name)
                else:
                    from faster_whisper import BatchedInferencePipeline, WhisperModel

                    model = BatchedInferencePipeline(
                        WhisperModel(model_name, device="auto", compute_type="int8")
                    )
                _model_cache[model_name] = model
        return _model_cache[model_name]

    def _run_asr(
        self,
        video_path: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> Transcript:
        """用 faster-whisper 批量转写，迭代分段时检查取消并上报进度。

        分段按批产出：取消最迟在当前一批识别完成后生效。"""
        try:
            model = self._get_model(progress)
            segments_iter, info = model.transcribe(str(video_path), **_ASR_OPTIONS)
            duration: float = info.duration if info.duration else 1.0
            language: str | None = info.language

            result_segments: list[TranscriptSegment] = []
            for seg in segments_iter:
                cancel.raise_if_cancelled()
                frac = min(1.0, seg.end / duration)
                progress(frac, "正在识别语音…")
                text = seg.text.strip()
                if text:
                    result_segments.append(
                        TranscriptSegment(start=seg.start, end=seg.end, text=text)
                    )

        except JobCancelled:
            raise
        except Exception as exc:
            raise VidLensError(
                ErrorCode.TRANSCRIBE_FAILED,
                f"语音识别失败：{exc}",
            ) from exc

        if not result_segments:
            return Transcript(source=TranscriptSource.NONE)

        return Transcript(
            source=TranscriptSource.ASR,
            language=language,
            segments=result_segments,
        )
