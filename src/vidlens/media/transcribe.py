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
from vidlens.media.subtitles import parse_vtt
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    ProgressCallback,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
)

# 模型缓存：{ model_name: WhisperModel }
_model_cache: dict[str, Any] = {}
_model_lock = threading.Lock()


def _extract_language_from_vtt_path(path: Path) -> str | None:
    """从 video.<lang>.vtt 中提取语言代码，例如 "zh-Hans" 或 "en"。"""
    name = path.stem  # e.g. "video.zh-Hans" or "video.en"
    parts = name.split(".", 1)
    if len(parts) == 2:
        return parts[1]
    return None


class MediaTranscriber:
    """实现 ``stages.Transcriber``。

    参数
    ----
    settings:
        运行配置（用到 ``whisper_model``）。
    model_factory:
        可选的 WhisperModel 工厂，签名 ``(model_name: str) -> WhisperModel``；
        单元测试注入假实现，None 时使用真实 faster-whisper。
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
        """字幕优先；无字幕时语音识别；无语音时返回空转写。"""
        # 1. 尝试字幕
        subtitle_result = self._try_subtitles(media)
        if subtitle_result is not None:
            return subtitle_result

        # 2. 检查音轨
        audio_check = self._audio_probe or self._default_audio_probe
        if not audio_check(media.video_path):
            return Transcript(source=TranscriptSource.NONE)

        # 3. 语音识别
        return self._run_asr(media.video_path, progress, cancel)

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
        """懒加载并缓存 WhisperModel（线程安全）。"""
        model_name = self._settings.whisper_model
        with _model_lock:
            if model_name not in _model_cache:
                progress(0, "首次运行需下载语音模型，请稍候…")
                if self._model_factory is not None:
                    model = self._model_factory(model_name)
                else:
                    from faster_whisper import WhisperModel

                    model = WhisperModel(model_name, device="auto", compute_type="int8")
                _model_cache[model_name] = model
        return _model_cache[model_name]

    def _run_asr(
        self,
        video_path: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> Transcript:
        """用 faster-whisper 转写，迭代分段时检查取消并上报进度。"""
        try:
            model = self._get_model(progress)
            segments_iter, info = model.transcribe(
                str(video_path),
                vad_filter=True,
            )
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
