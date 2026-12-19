"""测试 analysis/prompt.py：构造分析请求内容。

Spec 场景覆盖：
- 构造分析请求（12 张截图 + 转写 → 包含 12 张图片、每张前标注、完整转写）
"""

from __future__ import annotations

import base64
from pathlib import Path

from PIL import Image

from vidlens.analysis.prompt import (
    build_system_prompt,
    build_user_content,
)
from vidlens.models import (
    Frame,
    Platform,
    Transcript,
    TranscriptSegment,
    TranscriptSource,
    VideoMeta,
)


def _make_meta(
    title: str = "测试视频",
    platform: Platform = Platform.YOUTUBE,
    uploader: str = "测试用户",
    duration_s: float = 120.0,
    url: str = "https://www.youtube.com/watch?v=test123",
) -> VideoMeta:
    return VideoMeta(
        url=url,
        platform=platform,
        title=title,
        uploader=uploader,
        duration_s=duration_s,
    )


def _make_frames(n: int, tmp_path: Path) -> list[Frame]:
    """生成 n 个测试截图帧，使用 Pillow 在 tmp_path 下创建真实 JPEG。"""
    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    frames = []
    for i in range(n):
        fid = f"F{i + 1:02d}"
        fname = f"{fid}.jpg"
        img = Image.new("RGB", (10, 10), color=(i * 10, 0, 0))
        img.save(frames_dir / fname, format="JPEG")
        frames.append(Frame(id=fid, t=float(i * 10), path=f"frames/{fname}"))
    return frames


def _make_transcript(n_segments: int = 3) -> Transcript:
    segs = [
        TranscriptSegment(start=float(i * 10), end=float(i * 10 + 9), text=f"片段 {i + 1}")
        for i in range(n_segments)
    ]
    return Transcript(source=TranscriptSource.SUBTITLE, language="zh", segments=segs)


class TestBuildSystemPrompt:
    def test_contains_key_concepts(self) -> None:
        """系统提示应包含项目型/内容型的说明关键词。"""
        prompt = build_system_prompt()
        assert "项目型" in prompt
        assert "内容型" in prompt
        assert "frame_ids" in prompt
        assert "timestamp_s" in prompt
        assert "简体中文" in prompt

    def test_returns_string(self) -> None:
        prompt = build_system_prompt()
        assert isinstance(prompt, str)
        assert len(prompt) > 100


class TestBuildUserContent:
    def test_construction_scenario_12_frames(self, tmp_path: Path) -> None:
        """Spec 场景：构造分析请求 —— 12 张截图应包含 12 张图片，每张前有标注，并包含完整转写。"""
        meta = _make_meta()
        frames = _make_frames(12, tmp_path)
        transcript = _make_transcript(5)

        content = build_user_content(meta, transcript, frames, tmp_path)

        # 统计 image 类型块数量
        image_blocks = [b for b in content if b["type"] == "image"]
        assert len(image_blocks) == 12, "应有 12 张图片块"

        # 统计文本块中带 "[F" 格式标注的块
        text_blocks = [b for b in content if b["type"] == "text"]
        label_texts = [
            b
            for b in text_blocks
            if "[F" in str(b.get("text", "")) and "@" in str(b.get("text", ""))
        ]
        assert len(label_texts) == 12, "每张截图前应有一个 [FXX @ mm:ss] 文本标注"

    def test_frame_labels_format(self, tmp_path: Path) -> None:
        """每张截图的文本标注格式应为 [FXX @ mm:ss]。"""
        meta = _make_meta()
        frames = _make_frames(3, tmp_path)
        content = build_user_content(
            meta, transcript=_make_transcript(), frames=frames, job_dir=tmp_path
        )

        # 找到所有标注文本
        label_texts = [
            str(b["text"])
            for b in content
            if b["type"] == "text" and "[F" in str(b.get("text", ""))
        ]
        # F01 at t=0 → [F01 @ 00:00]
        assert any("F01" in t and "@" in t for t in label_texts)
        assert any("F02" in t and "@" in t for t in label_texts)

    def test_image_blocks_are_base64_jpeg(self, tmp_path: Path) -> None:
        """图片块应为 base64 编码的 JPEG。"""
        meta = _make_meta()
        frames = _make_frames(2, tmp_path)
        content = build_user_content(
            meta, transcript=_make_transcript(), frames=frames, job_dir=tmp_path
        )

        image_blocks = [b for b in content if b["type"] == "image"]
        for ib in image_blocks:
            assert ib["source"]["type"] == "base64"
            assert ib["source"]["media_type"] == "image/jpeg"
            # 验证是有效的 base64
            data = ib["source"]["data"]
            decoded = base64.standard_b64decode(data)
            assert len(decoded) > 0

    def test_transcript_included(self, tmp_path: Path) -> None:
        """转写文本应出现在 user content 中。"""
        meta = _make_meta()
        frames = _make_frames(1, tmp_path)
        transcript = _make_transcript(3)
        content = build_user_content(meta, transcript=transcript, frames=frames, job_dir=tmp_path)

        all_text = " ".join(str(b.get("text", "")) for b in content if b["type"] == "text")
        assert "片段 1" in all_text
        assert "片段 2" in all_text

    def test_no_speech_message(self, tmp_path: Path) -> None:
        """无语音时应写明「未检测到语音」相关说明。"""
        meta = _make_meta()
        frames = _make_frames(1, tmp_path)
        transcript = Transcript(source=TranscriptSource.NONE, segments=[])
        content = build_user_content(meta, transcript=transcript, frames=frames, job_dir=tmp_path)

        all_text = " ".join(str(b.get("text", "")) for b in content if b["type"] == "text")
        assert "未检测到语音" in all_text

    def test_metadata_in_content(self, tmp_path: Path) -> None:
        """视频元数据（标题、作者、平台、时长、链接）应出现在 content 中。"""
        meta = _make_meta(
            title="我的产品演示",
            uploader="张三",
            duration_s=90.0,
            url="https://www.youtube.com/watch?v=abc",
        )
        frames = _make_frames(1, tmp_path)
        content = build_user_content(
            meta, transcript=_make_transcript(), frames=frames, job_dir=tmp_path
        )

        all_text = " ".join(str(b.get("text", "")) for b in content if b["type"] == "text")
        assert "我的产品演示" in all_text
        assert "张三" in all_text
        assert "YouTube" in all_text
        assert "01:30" in all_text  # 90s → 01:30
        assert "https://www.youtube.com/watch?v=abc" in all_text

    def test_content_order(self, tmp_path: Path) -> None:
        """内容顺序：说明文字 → 元数据 → 截图 → 转写 → 输出要求。"""
        meta = _make_meta()
        frames = _make_frames(2, tmp_path)
        content = build_user_content(
            meta, transcript=_make_transcript(), frames=frames, job_dir=tmp_path
        )

        # 找到关键块的索引（使用更精确的匹配避免误判）
        indices: dict[str, int] = {}
        for i, block in enumerate(content):
            if block["type"] != "text":
                continue
            text = str(block.get("text", ""))
            if "根据截图" in text and indices.get("task") is None:
                indices["task"] = i
            if "## 视频信息" in text and indices.get("meta") is None:
                indices["meta"] = i
            if "## 视频截图" in text and "共" in text and indices.get("frames_header") is None:
                indices["frames_header"] = i
            if "## 转写文本" in text and indices.get("transcript") is None:
                indices["transcript"] = i
            if "## 输出要求" in text and indices.get("output_req") is None:
                indices["output_req"] = i

        # 验证顺序
        assert indices["task"] < indices["meta"]
        assert indices["meta"] < indices["frames_header"]
        assert indices["frames_header"] < indices["transcript"]
        assert indices["transcript"] < indices["output_req"]

    def test_no_frames(self, tmp_path: Path) -> None:
        """无截图时不应产生 image 块。"""
        meta = _make_meta()
        content = build_user_content(
            meta, transcript=_make_transcript(), frames=[], job_dir=tmp_path
        )
        image_blocks = [b for b in content if b["type"] == "image"]
        assert len(image_blocks) == 0


# ── add-audio-upload：纯音频分析 ──────────────────────────────────────────


def _texts(content: list[dict[str, object]]) -> str:
    return "\n".join(str(b["text"]) for b in content if b["type"] == "text")


class TestAudioOnlyContent:
    def _audio_meta(self) -> VideoMeta:
        return VideoMeta(
            url="local:播客第 12 期.mp3",
            platform=Platform.LOCAL,
            title="播客第 12 期",
            duration_s=3000.0,
            audio_only=True,
        )

    def test_audio_request(self, tmp_path: Path) -> None:
        """Scenario: 构造音频分析请求 → 无图片、有纯音频说明与完整转写、要求 frame_ids 为空"""
        content = build_user_content(self._audio_meta(), _make_transcript(120), [], tmp_path)
        assert not [b for b in content if b["type"] == "image"]
        text = _texts(content)
        assert "纯音频" in text and "没有画面" in text
        assert "## 音频信息" in text
        assert "片段 1" in text and "片段 120" in text
        assert "所有 frame_ids 必须为空数组" in text
        assert "请仅依据画面" not in text

    def test_video_request_unchanged(self, tmp_path: Path) -> None:
        """回归：视频任务（audio_only 默认假）的请求文本不变"""
        content = build_user_content(_make_meta(), _make_transcript(2), [], tmp_path)
        text = _texts(content)
        assert "请分析以下视频内容，根据截图和转写文本填写结构化分析报告。" in text
        assert "## 视频信息" in text
        assert "## 视频截图\n本次没有提供截图。" in text
        assert "纯音频" not in text
