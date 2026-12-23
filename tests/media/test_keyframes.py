"""测试 media/keyframes.py 的关键帧选取逻辑。

spec 场景对照：
- 多场景视频 (keyframe-extraction/多场景视频)
- 静态画面视频 (keyframe-extraction/静态画面视频)
- 相同画面多次出现 (keyframe-extraction/相同画面多次出现)
- 候选超过上限 (keyframe-extraction/候选超过上限)
"""

from __future__ import annotations

import contextlib
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, ClassVar

import imagehash
import pytest
from PIL import Image

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.media import ffmpeg, keyframes
from vidlens.media.ffmpeg import SceneTimeoutError, detect_scenes
from vidlens.media.keyframes import (
    HASH_DISTANCE_THRESHOLD,
    FfmpegFrameExtractor,
    compute_candidate_times,
    filter_candidates,
    hamming_distance,
)
from vidlens.models import CancelToken, Frame


def _noop_progress(frac: float, msg: str) -> None:
    pass


def _cancel_token() -> CancelToken:
    return CancelToken()


# ---------------------------------------------------------------------------
# 纯函数：compute_candidate_times
# ---------------------------------------------------------------------------


class TestComputeCandidateTimes:
    """compute_candidate_times 的单元测试。"""

    def test_head_frame_included(self) -> None:
        """多场景视频：候选列表始终包含开头帧。"""
        candidates = compute_candidate_times([], 100.0, 20)
        # 开头帧应为 max(0.5, 100 * 0.02) = 2.0
        assert 2.0 in candidates

    def test_head_frame_min_0_5(self) -> None:
        """多场景视频：短视频（时长×0.02 < 0.5）时开头帧为 0.5。"""
        candidates = compute_candidate_times([], 10.0, 20)
        # 10 * 0.02 = 0.2 < 0.5，所以开头帧为 0.5
        assert 0.5 in candidates

    def test_head_frame_not_exceed_duration(self) -> None:
        """多场景视频：开头帧时间不超过视频时长。"""
        candidates = compute_candidate_times([], 0.3, 20)
        assert all(t <= 0.3 for t in candidates)

    def test_scene_times_included(self) -> None:
        """多场景视频：场景切换时间都出现在候选中。"""
        scene_times = [5.0, 15.0, 25.0, 35.0]
        candidates = compute_candidate_times(scene_times, 60.0, 20)
        for t in scene_times:
            assert t in candidates

    def test_less_than_3_candidates_padded(self) -> None:
        """静态画面视频：候选少于 3 时均匀采样补足到 min(3, max_frames)。"""
        # 静态视频无场景切换，只有开头帧 1 个
        candidates = compute_candidate_times([], 60.0, 20)
        assert len(candidates) >= 3

    def test_padded_times_distributed(self) -> None:
        """静态画面视频：补充的时间点分布在视频不同位置。"""
        candidates = compute_candidate_times([], 60.0, 20)
        assert len(candidates) >= 3
        # 时间应跨越视频的不同部分
        assert max(candidates) > 30.0, "应有时间点在视频后半段"

    def test_zero_duration_returns_empty(self) -> None:
        """边界：时长为 0 时返回空列表。"""
        assert compute_candidate_times([10.0], 0.0, 20) == []

    def test_max_frames_1_pads_to_1(self) -> None:
        """边界：max_frames=1 时目标最小值为 min(3,1)=1，不强求补足。"""
        candidates = compute_candidate_times([], 60.0, 1)
        assert len(candidates) >= 1

    def test_sorted_output(self) -> None:
        """候选列表按时间排序。"""
        scene_times = [30.0, 10.0, 50.0, 5.0]
        candidates = compute_candidate_times(scene_times, 60.0, 20)
        assert candidates == sorted(candidates)


# ---------------------------------------------------------------------------
# 纯函数：filter_candidates
# ---------------------------------------------------------------------------


class TestFilterCandidates:
    """filter_candidates 的单元测试。"""

    def test_no_hashes_no_dedup(self) -> None:
        """相同画面多次出现：candidate_hashes=None 时跳过去重。"""
        candidates = [1.0, 2.0, 3.0, 4.0, 5.0]
        result = filter_candidates(candidates, 10)
        assert result == candidates

    def test_duplicate_hashes_removed(self) -> None:
        """相同画面多次出现：汉明距离 ≤ 阈值时去重，保留时间更早的。"""
        candidates = [1.0, 2.0, 3.0]
        # hash 1 和 hash 2 距离 = 0（相同），hash 3 距离 10（不同）
        hashes = [100, 100, 200]

        def dist(a: int, b: int) -> int:
            return abs(a - b)

        result = filter_candidates(candidates, 10, candidate_hashes=hashes, distance_fn=dist)
        # 1.0 和 2.0 重复，保留 1.0（更早）
        assert 1.0 in result
        assert 2.0 not in result
        assert 3.0 in result

    def test_hash_at_threshold_is_duplicate(self) -> None:
        """相同画面多次出现：距离正好等于阈值视为重复。"""
        candidates = [1.0, 2.0]
        hashes = [0, HASH_DISTANCE_THRESHOLD]

        def dist(a: int, b: int) -> int:
            return abs(a - b)

        result = filter_candidates(candidates, 10, candidate_hashes=hashes, distance_fn=dist)
        assert len(result) == 1
        assert result[0] == 1.0

    def test_hash_above_threshold_not_duplicate(self) -> None:
        """相同画面多次出现：距离大于阈值不视为重复。"""
        candidates = [1.0, 2.0]
        hashes = [0, HASH_DISTANCE_THRESHOLD + 1]

        def dist(a: int, b: int) -> int:
            return abs(a - b)

        result = filter_candidates(candidates, 10, candidate_hashes=hashes, distance_fn=dist)
        assert len(result) == 2

    def test_none_hash_always_kept(self) -> None:
        """相同画面多次出现：hash 为 None 的帧始终保留（无法比较）。"""
        candidates = [1.0, 2.0, 3.0]
        hashes = [None, 100, 100]

        def dist(a: int, b: int) -> int:
            return abs(a - b)

        result = filter_candidates(candidates, 10, candidate_hashes=hashes, distance_fn=dist)
        assert 1.0 in result  # None hash，始终保留
        # 2.0 和 3.0 重复，保留 2.0
        assert 2.0 in result
        assert 3.0 not in result

    def test_limit_applied(self) -> None:
        """候选超过上限：超过 max_frames 时截断到上限。"""
        candidates = [float(i) for i in range(50)]
        result = filter_candidates(candidates, 20)
        assert len(result) == 20

    def test_limit_covers_head_and_tail(self) -> None:
        """候选超过上限：覆盖头尾。"""
        candidates = [float(i) for i in range(50)]
        result = filter_candidates(candidates, 20)
        assert result[0] == 0.0
        assert result[-1] == 49.0

    def test_sorted_output(self) -> None:
        """过滤后结果按时间排序。"""
        candidates = [5.0, 1.0, 3.0, 2.0, 4.0]
        result = filter_candidates(candidates, 10)
        assert result == sorted(result)

    def test_50_candidates_limit_20(self) -> None:
        """候选超过上限：50 个候选、上限 20，最终保留 20 张，覆盖头尾，编号按时间递增。"""
        candidates = [float(i) for i in range(50)]
        result = filter_candidates(candidates, 20)
        assert len(result) == 20
        assert result == sorted(result)
        assert result[0] == 0.0
        assert result[-1] == 49.0


# ---------------------------------------------------------------------------
# 集成测试：FfmpegFrameExtractor（使用真实 ffmpeg 生成测试视频）
# ---------------------------------------------------------------------------


def _has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _generate_scene_video(output: Path) -> None:
    """生成包含三个明显场景切换的测试视频（testsrc / smptebars / testsrc2，每段 3 秒）。

    使用 320x240 低分辨率减少生成时间；三个源视觉差异足够大。
    """
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=320x240:rate=10:duration=3",
        "-f",
        "lavfi",
        "-i",
        "smptebars=size=320x240:rate=10:duration=3",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x240:rate=10:duration=3",
        "-filter_complex",
        "[0:v][1:v][2:v]concat=n=3:v=1[outv]",
        "-map",
        "[outv]",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(output),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _generate_static_video(output: Path, duration: int = 60) -> None:
    """生成几乎静止的视频（灰色，60 秒）。"""
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        f"color=c=gray:size=640x360:duration={duration}:rate=5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        str(output),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _generate_silent_audio_video(output: Path) -> None:
    """生成带静音音轨的视频（5 秒）。"""
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:size=320x240:duration=5:rate=5",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=44100:cl=mono",
        "-t",
        "5",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        "-pix_fmt",
        "yuv420p",
        str(output),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _generate_no_audio_video(output: Path) -> None:
    """生成不带音轨的视频（5 秒）。"""
    cmd = [
        "ffmpeg",
        "-y",
        "-f",
        "lavfi",
        "-i",
        "color=c=black:size=320x240:duration=5:rate=5",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-an",
        str(output),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestFfmpegFrameExtractorIntegration:
    """FfmpegFrameExtractor 集成测试，使用 ffmpeg -f lavfi 生成视频。"""

    def test_multi_scene_video_produces_multiple_frames(self, tmp_path: Path) -> None:
        """多场景视频：红/绿/蓝三色场景视频产出 ≥3 张截图，编号递增，时间递增。"""
        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20, scene_threshold=0.3))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        assert len(frames) >= 3, f"预期 ≥3 帧，实际 {len(frames)}"
        ids = [f.id for f in frames]
        assert ids == sorted(ids), "帧 ID 应递增"
        times = [f.t for f in frames]
        assert times == sorted(times), "帧时间应递增"

    def test_frames_max_edge_1280(self, tmp_path: Path) -> None:
        """数量上限与时间戳：截图长边不超过 1280 像素。"""
        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        from PIL import Image

        for frame in frames:
            img_path = tmp_path / frame.path
            if img_path.exists():
                img = Image.open(img_path)
                assert max(img.size) <= 1280, f"{frame.id}: 长边 {max(img.size)} > 1280"

    def test_frame_ids_numbered(self, tmp_path: Path) -> None:
        """数量上限与时间戳：帧 ID 形如 F01、F02…（两位数）。"""
        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        for i, frame in enumerate(frames, start=1):
            expected_id = f"F{i:02d}"
            assert frame.id == expected_id

    def test_static_video_produces_at_least_3_frames(self, tmp_path: Path) -> None:
        """静态画面视频：60 秒几乎静止的视频仍产出 ≥3 张截图，时间分布在不同位置。"""
        video = tmp_path / "static.mp4"
        _generate_static_video(video, duration=60)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20, scene_threshold=0.3))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        assert len(frames) >= 3, f"静态视频应产出 ≥3 帧，实际 {len(frames)}"
        times = [f.t for f in frames]
        assert max(times) > 20.0, "应有时间点在视频后段"

    def test_frame_path_relative_to_job_dir(self, tmp_path: Path) -> None:
        """数量上限与时间戳：Frame.path 相对任务目录，格式为 frames/F01.jpg。"""
        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        for frame in frames:
            assert frame.path.startswith("frames/"), f"路径应以 frames/ 开头：{frame.path}"
            assert frame.path.endswith(".jpg")

    def test_candidate_files_cleaned_up(self, tmp_path: Path) -> None:
        """候选超过上限：未入选的 _cand_*.jpg 文件被删除。"""
        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        extractor = FfmpegFrameExtractor(Settings(max_frames=20))
        frames_dir = tmp_path / "frames"
        extractor.extract(video, frames_dir, None, _noop_progress, _cancel_token())

        cand_files = list(frames_dir.glob("_cand_*.jpg"))
        assert cand_files == [], f"临时候选文件应被删除：{cand_files}"


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestGrabFrameScaling:
    """grab_frame 长边缩放行为：竖版视频、横版视频、小图不放大。"""

    def test_portrait_video_long_side_capped(self, tmp_path: Path) -> None:
        """数量上限与时间戳：1080x1920 竖版视频截图长边不超过 1280，宽高比保持。"""
        video = tmp_path / "portrait.mp4"
        # 生成 1080x1920 竖版视频（2 秒）
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=gray:size=1080x1920:duration=2:rate=5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        from PIL import Image

        from vidlens.media.ffmpeg import grab_frame

        out = tmp_path / "frame.jpg"
        grab_frame(video, 0.5, out)

        assert out.exists(), "截图文件应存在"
        img = Image.open(out)
        w, h = img.size
        assert max(w, h) <= 1280, f"竖版视频长边应 ≤1280，实际 {w}x{h}"
        # 宽高比检查：1080/1920 = 0.5625，允许 ±1 像素误差
        expected_ratio = 1080 / 1920
        actual_ratio = w / h
        assert abs(actual_ratio - expected_ratio) < 0.02, (
            f"宽高比偏差过大：期望 {expected_ratio:.3f}，实际 {actual_ratio:.3f}"
        )

    def test_landscape_video_long_side_capped(self, tmp_path: Path) -> None:
        """数量上限与时间戳：1920x1080 横版视频截图长边不超过 1280。"""
        video = tmp_path / "landscape.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:size=1920x1080:duration=2:rate=5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        from PIL import Image

        from vidlens.media.ffmpeg import grab_frame

        out = tmp_path / "frame.jpg"
        grab_frame(video, 0.5, out)

        img = Image.open(out)
        w, h = img.size
        assert max(w, h) <= 1280, f"横版视频长边应 ≤1280，实际 {w}x{h}"

    def test_small_image_not_upscaled(self, tmp_path: Path) -> None:
        """数量上限与时间戳：640x360 小图截帧后尺寸不放大。"""
        video = tmp_path / "small.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=green:size=640x360:duration=2:rate=5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        from PIL import Image

        from vidlens.media.ffmpeg import grab_frame

        out = tmp_path / "frame.jpg"
        grab_frame(video, 0.5, out)

        img = Image.open(out)
        w, h = img.size
        assert w <= 640, f"宽度不应放大：{w} > 640"
        assert h <= 360, f"高度不应放大：{h} > 360"


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestHasAudioIntegration:
    """has_audio 集成测试。"""

    def test_has_audio_with_audio_track(self, tmp_path: Path) -> None:
        """无语音：带静音音轨的视频检测为有音轨。"""
        video = tmp_path / "with_audio.mp4"
        _generate_silent_audio_video(video)

        from vidlens.media.ffmpeg import has_audio

        assert has_audio(video) is True

    def test_has_audio_without_audio_track(self, tmp_path: Path) -> None:
        """无语音：不带音轨的视频检测为无音轨。"""
        video = tmp_path / "no_audio.mp4"
        _generate_no_audio_video(video)

        from vidlens.media.ffmpeg import has_audio

        assert has_audio(video) is False


# ---------------------------------------------------------------------------
# 问题1：截图失败的候选不应产生 Frame（审查修复测试）
# ---------------------------------------------------------------------------


class TestFailedGrabExcluded:
    """截图失败的候选应被剔除，不应产生指向不存在文件的 Frame。"""

    def test_failed_grab_excluded_from_frames(self, tmp_path: Path) -> None:
        """问题1：注入失败的 grab 函数，断言失败帧不出现在返回结果中。"""
        from vidlens.errors import ErrorCode, VidLensError
        from vidlens.media.keyframes import FfmpegFrameExtractor
        from vidlens.models import CancelToken

        # 注入 grab 函数：只有 t=0.5 成功，其他时间失败

        def _grab_fn(path: Path, t: float, out_path: Path, max_edge: int = 1280) -> None:
            if abs(t - 0.5) < 0.1:
                # 创建一个合法的 1x1 JPEG（最小合法 JPEG）
                out_path.write_bytes(
                    b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
                    b"\xff\xdb\x00C\x00\x08\x06\x06\x07\x06\x05\x08\x07\x07\x07\t\t"
                    b"\x08\n\x0c\x14\r\x0c\x0b\x0b\x0c\x19\x12\x13\x0f\x14\x1d\x1a"
                    b"\x1f\x1e\x1d\x1a\x1c\x1c $.' \",#\x1c\x1c(7),01444\x1f'9=82<.342\x1e\x1f"
                    b"\xff\xc0\x00\x0b\x08\x00\x01\x00\x01\x01\x01\x11\x00\xff\xc4\x00\x1f\x00"
                    b"\x00\x01\x05\x01\x01\x01\x01\x01\x01\x00\x00\x00\x00\x00\x00\x00"
                    b"\x00\x01\x02\x03\x04\x05\x06\x07\x08\t\n\x0b\xff\xda\x00\x08\x01"
                    b"\x01\x00\x00?\x00\xf5\x0a\xff\xd9"
                )
            else:
                raise VidLensError(ErrorCode.FRAMES_FAILED, f"模拟截图失败 t={t}")

        # 创建 extractor，注入假 grab
        extractor = FfmpegFrameExtractor(Settings(max_frames=20, scene_threshold=0.3))

        frames_dir = tmp_path / "frames"
        frames_dir.mkdir()

        # 直接调用内部方法来测试：用 duration=10.0，candidates=[0.5, 3.33, 6.67]
        # 这些候选中 t=0.5 成功，其他失败
        from vidlens.media.keyframes import compute_candidate_times

        candidates = compute_candidate_times([], 10.0, 20)
        # 确保 0.5 在候选中，其他时间也在候选中
        assert 0.5 in candidates

        # 调用真实 extract，注入 grab_fn
        frames = extractor._extract_with_grab(
            candidates=candidates,
            duration=10.0,
            video_path=tmp_path / "fake.mp4",
            frames_dir=frames_dir,
            progress=_noop_progress,
            cancel=CancelToken(),
            grab_fn=_grab_fn,
        )

        assert len(frames) >= 1, "至少应有 1 帧（t=0.5 成功）"
        for frame in frames:
            assert (frames_dir / f"{frame.id}.jpg").exists(), f"{frame.id} 的文件不存在但仍被返回"

    @pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
    def test_time_beyond_duration_clamped(self, tmp_path: Path) -> None:
        """问题1：候选时间略超过视频时长时，自动夹到 duration-0.1，截图成功。"""
        # 生成 2 秒视频
        video = tmp_path / "short.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=red:size=320x240:duration=2:rate=10",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        from vidlens.media.keyframes import FfmpegFrameExtractor
        from vidlens.models import CancelToken

        # duration_s=2.0；场景检测可能返回接近末尾的时间，
        # 均匀采样也可能产生 t=1.5 或 t=2.0 等
        extractor = FfmpegFrameExtractor(Settings(max_frames=20, scene_threshold=0.3))
        frames_dir = tmp_path / "frames"
        frames = extractor.extract(video, frames_dir, 2.0, _noop_progress, CancelToken())

        assert len(frames) >= 1, f"2 秒视频应至少产出 1 帧，实际 {len(frames)}"
        for frame in frames:
            img_path = frames_dir / f"{frame.id}.jpg"
            assert img_path.exists(), f"{frame.id}.jpg 不存在"


# ---------------------------------------------------------------------------
# 问题2：detect_scenes 可取消（审查修复测试）
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestDetectScenesCancellable:
    """detect_scenes 应在收到取消信号后 2 秒内抛 JobCancelled 并终止子进程。"""

    def test_cancel_detect_scenes_within_2s(self, tmp_path: Path) -> None:
        """问题2：取消后 detect_scenes 在 2 秒内抛 JobCancelled 并终止子进程。

        策略：使用一个帧数很多的视频（1280x720 × 60s × 25fps = 1500 帧），
        在进程刚启动时（0.1s）就发出取消，断言在 2s 内收到 JobCancelled。
        """
        import threading
        import time

        from vidlens.errors import JobCancelled
        from vidlens.media.ffmpeg import detect_scenes
        from vidlens.models import CancelToken

        # 生成 1280x720 × 60 秒视频，确保 scene 检测需要至少一段时间
        video = tmp_path / "long.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=1280x720:rate=25:duration=60",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        cancel = CancelToken()
        result: list[Exception] = []
        started = threading.Event()

        def _run() -> None:
            started.set()
            try:
                detect_scenes(video, 0.1, cancel=cancel)
                result.append(RuntimeError("未抛出 JobCancelled"))
            except Exception as exc:
                result.append(exc)

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        started.wait(timeout=2.0)
        # 等进程启动后立即取消
        time.sleep(0.1)
        cancel.cancel()

        t.join(timeout=5.0)
        assert not t.is_alive(), "detect_scenes 应在 5 秒内返回"
        assert len(result) == 1
        assert isinstance(result[0], JobCancelled), f"应抛 JobCancelled，实际：{result[0]!r}"

    def test_cancel_before_start_raises_immediately(self, tmp_path: Path) -> None:
        """问题2：取消已设置时，detect_scenes 在第一次轮询就抛 JobCancelled。"""
        import time

        from vidlens.errors import JobCancelled
        from vidlens.media.ffmpeg import detect_scenes
        from vidlens.models import CancelToken

        # 任意视频（取消在进程启动后立即检测到）
        video = tmp_path / "any.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:size=320x240:duration=30:rate=5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(video),
            ],
            check=True,
            capture_output=True,
        )

        cancel = CancelToken()
        cancel.cancel()  # 预先取消

        t0 = time.monotonic()
        with pytest.raises(JobCancelled):
            detect_scenes(video, 0.3, cancel=cancel)
        elapsed = time.monotonic() - t0
        assert elapsed < 2.0, f"应在 2 秒内返回，实际耗时 {elapsed:.2f}s"


# ---------------------------------------------------------------------------
# 问题3：超时降级到 max_frames 均匀采样（审查修复测试）
# ---------------------------------------------------------------------------


class TestDetectScenesTimeoutFallback:
    """detect_scenes 超时时降级到 max_frames 均匀采样，不只是 3 张。"""

    @pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
    def test_timeout_fallback_uses_max_frames(self, tmp_path: Path) -> None:
        """问题3：模拟超时，降级后帧数等于 max_frames（=10），而非只有 3。"""
        from vidlens.errors import ErrorCode, VidLensError
        from vidlens.media.keyframes import FfmpegFrameExtractor
        from vidlens.models import CancelToken

        video = tmp_path / "scene.mp4"
        _generate_scene_video(video)

        # 注入一个极短超时的 detect_scenes（0.001 秒一定超时）

        def _timeout_detect(
            path: Path,
            threshold: float,
            cancel: CancelToken | None = None,
            timeout: float | None = None,
        ) -> list[float]:
            raise VidLensError(ErrorCode.FRAMES_FAILED, "场景检测超时，已改为均匀截图")

        progress_messages: list[str] = []

        def _capture_progress(frac: float, msg: str) -> None:
            progress_messages.append(msg)

        extractor = FfmpegFrameExtractor(Settings(max_frames=10, scene_threshold=0.3))
        frames_dir = tmp_path / "frames"
        frames = extractor._extract_with_detect(
            video_path=video,
            frames_dir=frames_dir,
            duration=9.0,
            progress=_capture_progress,
            cancel=CancelToken(),
            detect_fn=_timeout_detect,
        )

        assert len(frames) == 10, f"超时后应降级到 max_frames=10，实际 {len(frames)}"
        timeout_msgs = [m for m in progress_messages if "超时" in m]
        assert timeout_msgs, "应有超时降级进度消息"


# ---------------------------------------------------------------------------
# @pytest.mark.slow：真实 faster-whisper tiny 模型
# ---------------------------------------------------------------------------


@pytest.mark.slow
def test_asr_silent_video_produces_empty_transcript(tmp_path: Path) -> None:
    """@slow：真实 faster-whisper tiny 模型转写静音音轨视频 → 空转写。"""
    if not _has_ffmpeg():
        pytest.skip("需要 ffmpeg")

    video = tmp_path / "silent.mp4"
    _generate_silent_audio_video(video)

    settings = Settings(whisper_model="tiny")
    from vidlens.media.transcribe import MediaTranscriber
    from vidlens.models import DownloadedMedia, TranscriptSource

    media = DownloadedMedia(video_path=video)
    t = MediaTranscriber(settings)
    result = t.transcribe(media, _noop_progress, CancelToken())

    assert result.source == TranscriptSource.NONE, (
        f"静音视频应返回 source=none，实际 source={result.source}，segments={result.segments}"
    )


def test_non_timeout_detect_failure_message_says_failed(tmp_path: Path) -> None:
    """复审 N4：场景检测非超时失败时，降级提示不应写“超时”。"""
    from vidlens.errors import ErrorCode, VidLensError
    from vidlens.media.keyframes import FfmpegFrameExtractor

    settings = Settings(data_dir=tmp_path, max_frames=3)
    extractor = FfmpegFrameExtractor(settings)
    messages: list[str] = []

    def failing_detect(p: Path, thr: float, c: CancelToken, to: float) -> list[float]:
        raise VidLensError(ErrorCode.FRAMES_FAILED, "ffmpeg 退出码 1")

    # 无真实视频，截图阶段失败无妨；只关心降级提示
    with contextlib.suppress(VidLensError):
        extractor._extract_with_detect(
            tmp_path / "v.mp4",
            tmp_path / "frames",
            10.0,
            lambda f, m: messages.append(m),
            CancelToken(),
            failing_detect,
        )
    assert any("场景检测失败" in m for m in messages), messages
    assert not any("超时" in m for m in messages), messages


# ---------------------------------------------------------------------------
# 截图耗时不随切换次数增长（faster-keyframes）
# ---------------------------------------------------------------------------

_THUMB_BYTES = 64 * 64


def _noise_image(seed: int, size: int = 64) -> Image.Image:
    """生成确定性的色块噪声图，不同 seed 的感知哈希差异很大。"""
    rng = random.Random(seed)
    img = Image.frombytes("L", (8, 8), bytes(rng.randrange(256) for _ in range(64)))
    return img.resize((size, size), Image.Resampling.NEAREST)


def _install_fakes(
    monkeypatch: pytest.MonkeyPatch,
    scene_times: list[float],
    thumbs: bytes | None,
    fail_at: Callable[[float], bool] = lambda t: False,
    seed_at: Callable[[float], int] = lambda t: round(t * 1000),
) -> list[float]:
    """替换场景检测与截图，返回记录正式截图时间点的列表。"""
    grabbed: list[float] = []

    def fake_detect(
        path: Path,
        threshold: float,
        cancel: CancelToken | None = None,
        timeout: float | None = None,
        thumbs_path: Path | None = None,
    ) -> list[float]:
        if thumbs is not None and thumbs_path is not None:
            thumbs_path.write_bytes(thumbs)
        return list(scene_times)

    def fake_grab(
        path: Path,
        t: float,
        out_path: Path,
        max_edge: int = 1280,
        cancel: CancelToken | None = None,
    ) -> None:
        grabbed.append(t)
        if fail_at(t):
            raise VidLensError(ErrorCode.FRAMES_FAILED, "模拟截图失败")
        _noise_image(seed_at(t)).save(out_path, "JPEG")

    monkeypatch.setattr(keyframes, "detect_scenes", fake_detect)
    monkeypatch.setattr(keyframes, "grab_frame", fake_grab)
    return grabbed


def _thumbs_for(scene_times: list[float]) -> bytes:
    return b"".join(_noise_image(round(t * 1000)).tobytes() for t in scene_times)


def _extract(tmp_path: Path, duration: float, max_frames: int = 20) -> list[Frame]:
    extractor = FfmpegFrameExtractor(Settings(max_frames=max_frames))
    return extractor.extract(
        tmp_path / "fake.mp4", tmp_path / "frames", duration, _noop_progress, CancelToken()
    )


class TestGrabOnlySelected:
    """截图耗时不随切换次数增长。"""

    def test_600_distinct_cuts_grab_at_most_25(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """切换很多的长视频：600 个互不相同的切换，产出 20 张，正式截图 ≤25 次。"""
        cuts = [float(i) for i in range(1, 601)]
        grabbed = _install_fakes(monkeypatch, cuts, _thumbs_for(cuts))

        frames = _extract(tmp_path, 601.0)

        assert len(frames) == 20
        assert frames[0].t == 1.0
        assert frames[-1].t == 600.0
        assert len(grabbed) <= 25, f"正式截图 {len(grabbed)} 次"
        names = sorted(p.name for p in (tmp_path / "frames").iterdir())
        assert names == [f"F{i:02d}.jpg" for i in range(1, 21)]

    def test_clamped_cut_is_hashed_from_real_grab(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """夹紧的切换点缩略图不代表截图时刻：先截图再算哈希。"""
        cuts = [2.0, 4.0, 9.98]
        # 9.98 的缩略图与 4.0 相同，但夹紧后 9.9 实际截到的是另一幅画面
        thumbs = _thumbs_for([2.0, 4.0, 4.0])
        grabbed = _install_fakes(monkeypatch, cuts, thumbs)

        frames = _extract(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 2.0, 4.0, 9.9]
        assert sorted(grabbed) == [0.5, 2.0, 4.0, 9.9]

    def test_cuts_clamped_to_same_time_grabbed_once(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """多个切换点夹到同一时刻：只截一次、只出一帧。"""
        cuts = [2.0, 9.95, 9.98]
        grabbed = _install_fakes(monkeypatch, cuts, _thumbs_for(cuts))

        frames = _extract(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 2.0, 9.9]
        assert sorted(grabbed) == [0.5, 2.0, 9.9]

    @pytest.mark.parametrize(
        "thumbs",
        [None, b"", _thumbs_for([1.0, 2.0]), _thumbs_for([1.0, 2.0, 3.0, 4.0]) + b"x"],
        ids=["缺失", "空文件", "数量不足", "大小不对"],
    )
    def test_unusable_thumbnails_fall_back(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
        thumbs: bytes | None,
    ) -> None:
        """缩略图不可用：退回逐个候选截图，结果正确。"""
        cuts = [1.0, 2.0, 3.0, 4.0]
        grabbed = _install_fakes(monkeypatch, cuts, thumbs)

        frames = _extract(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 1.0, 2.0, 3.0, 4.0]
        assert sorted(grabbed) == [0.5, 1.0, 2.0, 3.0, 4.0]
        assert "缩略图" in caplog.text

    def test_failed_selected_grab_is_dropped(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """入选时间点截图失败：剔除该帧，其余照常。"""
        cuts = [1.0, 2.0, 3.0, 4.0]
        _install_fakes(monkeypatch, cuts, _thumbs_for(cuts), fail_at=lambda t: t == 2.0)

        frames = _extract(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 1.0, 3.0, 4.0]
        assert [f.id for f in frames] == ["F01", "F02", "F03", "F04"]

    def test_failed_selected_grabs_are_supplemented(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """入选帧失败后不足 3 张时均匀补足。"""
        cuts = [1.0, 2.0, 3.0, 4.0]
        _install_fakes(monkeypatch, cuts, _thumbs_for(cuts), fail_at=lambda t: t in cuts)

        frames = _extract(tmp_path, 10.0)

        assert len(frames) == 3

    def test_all_grabs_failed_raises(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """全部截图失败仍抛 FRAMES_FAILED。"""
        cuts = [1.0, 2.0]
        _install_fakes(monkeypatch, cuts, _thumbs_for(cuts), fail_at=lambda t: True)

        with pytest.raises(VidLensError) as info:
            _extract(tmp_path, 10.0)

        assert info.value.code == ErrorCode.FRAMES_FAILED

    def test_filter_candidates_responds_to_cancel(self) -> None:
        """大量候选去重时响应取消。"""
        cancel = CancelToken()
        cancel.cancel()

        with pytest.raises(JobCancelled):
            filter_candidates([1.0, 2.0], 20, candidate_hashes=[0, 255], cancel=cancel)

    def test_hamming_distance_dedup(self) -> None:
        """整数哈希按汉明距离去重。"""
        hashes = [0, 0b111111, 0b1111111, 1 << 63]

        result = filter_candidates(
            [1.0, 2.0, 3.0, 4.0], 20, candidate_hashes=hashes, distance_fn=hamming_distance
        )

        assert result == [1.0, 3.0]


def _generate_still_sequence(tmp_path: Path, output: Path, shots: list[tuple[int, float]]) -> None:
    """按 (图片编号, 时长) 序列拼出硬切视频（10fps）。"""
    lines: list[str] = []
    for seed, seconds in shots:
        png = tmp_path / f"still_{seed}.png"
        _noise_image(seed, 320).save(png)
        lines += [f"file '{png.name}'"] * round(seconds * 10)
    listing = tmp_path / "list.txt"
    listing.write_text("\n".join(lines), encoding="utf-8")
    subprocess.run(
        [
            "ffmpeg", "-y", "-r", "10", "-f", "concat", "-safe", "0", "-i", str(listing),
            "-vf", "setpts=N/10/TB", "-r", "10", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(output),
        ],
        check=True,
        capture_output=True,
    )  # fmt: skip


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestThumbnailsWithFfmpeg:
    """用真实 ffmpeg 验证缩略图。"""

    def test_four_alternating_shots(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """4 个画面反复切换：只保留各画面最早的一张。"""
        video = tmp_path / "loop.mp4"
        _generate_still_sequence(tmp_path, video, [(i % 4, 1.0) for i in range(100)])
        grabbed: list[float] = []
        real_grab = keyframes.grab_frame

        def counting_grab(
            path: Path,
            t: float,
            out_path: Path,
            max_edge: int = 1280,
            cancel: CancelToken | None = None,
        ) -> None:
            grabbed.append(t)
            real_grab(path, t, out_path, max_edge, cancel=cancel)

        monkeypatch.setattr(keyframes, "grab_frame", counting_grab)

        frames = FfmpegFrameExtractor(Settings()).extract(
            video, tmp_path / "frames", None, _noop_progress, CancelToken()
        )

        assert [f.t for f in frames] == [1.0, 2.0, 3.0, 4.0]
        assert len(grabbed) == 4, grabbed

    @pytest.mark.parametrize(
        ("name", "shots"),
        [
            ("uneven.mp4", [(1, 1.0), (2, 0.2), (3, 0.2), (4, 3.0), (5, 0.5), (6, 2.0)]),
            ("one_cut.avi", [(1, 1.0), (2, 1.0)]),
        ],
    )
    def test_one_thumbnail_per_cut(
        self, tmp_path: Path, name: str, shots: list[tuple[int, float]]
    ) -> None:
        """缩略图与切换点一一对应（含间隔不均匀、帧时长大于 1/25 秒的视频）。"""
        video = tmp_path / name
        _generate_still_sequence(tmp_path, video, shots)
        thumbs = tmp_path / "thumbs.raw"

        times = detect_scenes(video, 0.3, thumbs_path=thumbs)

        assert len(times) == len(shots) - 1
        data = thumbs.read_bytes()
        assert len(data) == len(times) * _THUMB_BYTES
        for i, (seed, _) in enumerate(shots[1:]):
            chunk = data[i * _THUMB_BYTES : (i + 1) * _THUMB_BYTES]
            thumb = Image.frombytes("L", (64, 64), chunk)
            assert imagehash.phash(thumb) - imagehash.phash(_noise_image(seed, 320)) <= 6

    def test_low_frame_rate_source(self, tmp_path: Path) -> None:
        """帧时长很长（30 秒一帧）时仍是每个切换点一张缩略图。"""
        video = tmp_path / "slow.mkv"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-f", "lavfi", "-i", "color=c=red:s=64x64:r=1/30:d=90",
                "-f", "lavfi", "-i", "color=c=white:s=64x64:r=1/30:d=30",
                "-filter_complex", "[0][1]concat", str(video),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        thumbs = tmp_path / "thumbs.raw"

        times = detect_scenes(video, 0.3, thumbs_path=thumbs)

        assert len(times) == 1
        assert thumbs.stat().st_size == _THUMB_BYTES

    def test_cancel_leaves_no_temp_files(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消检测后很快以 JobCancelled 结束，且没有残留临时文件。"""
        video = tmp_path / "long.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=60",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        temp_root = tmp_path / "tmp"
        temp_root.mkdir()
        monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
        cancel = CancelToken()
        errors: list[BaseException] = []

        def run() -> None:
            try:
                FfmpegFrameExtractor(Settings()).extract(
                    video, tmp_path / "frames", 60.0, _noop_progress, cancel
                )
            except BaseException as exc:
                errors.append(exc)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        deadline = time.monotonic() + 5.0
        while not list(temp_root.iterdir()) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert list(temp_root.iterdir()), "检测期间应使用临时目录"
        cancel.cancel()
        worker.join(timeout=10.0)

        assert not worker.is_alive()
        assert len(errors) == 1 and isinstance(errors[0], JobCancelled), errors
        assert list(temp_root.iterdir()) == []


# ---------------------------------------------------------------------------
# 缩略图只用于提速：不可用、不可信或对不上时结果与逐个截图一致
# ---------------------------------------------------------------------------


def _shot_fakes(
    monkeypatch: pytest.MonkeyPatch,
    shots: list[int],
    *,
    thumb_shots: list[int] | None = None,
    fail_at: Callable[[float], bool] = lambda t: False,
) -> list[float]:
    """第 i 个切换点位于 i+1 秒、画面编号 shots[i]；开头帧画面编号 0。"""
    cuts = [float(i + 1) for i in range(len(shots))]
    thumbs = b"".join(_noise_image(s).tobytes() for s in (thumb_shots or shots))
    return _install_fakes(
        monkeypatch,
        cuts,
        thumbs,
        fail_at=fail_at,
        seed_at=lambda t: shots[int(t) - 1] if t >= 1 else 0,
    )


def _extract_with_progress(
    tmp_path: Path, duration: float, max_frames: int = 20
) -> tuple[list[Frame], list[float]]:
    fractions: list[float] = []
    frames = FfmpegFrameExtractor(Settings(max_frames=max_frames)).extract(
        tmp_path / "fake.mp4",
        tmp_path / "frames",
        duration,
        lambda f, m: fractions.append(f),
        CancelToken(),
    )
    return frames, fractions


def _assert_monotonic(fractions: list[float]) -> None:
    assert fractions == sorted(fractions), fractions
    assert all(0.0 <= f <= 1.0 for f in fractions), fractions


class TestThumbnailTrust:
    def test_asymmetric_repeats_dedup_by_their_own_thumbnail(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """非对称重复序列：按各自缩略图去重，且不需要额外截图。"""
        grabbed = _shot_fakes(monkeypatch, [1, 2, 1, 3, 2, 4, 5])

        frames = _extract(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 1.0, 2.0, 4.0, 6.0, 7.0]
        assert sorted(grabbed) == [0.5, 1.0, 2.0, 4.0, 6.0, 7.0]

    def test_mismatched_grab_falls_back_to_real_hashes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """截图与缩略图画面不符：放弃缩略图，逐个截图后按真实画面挑选，已截的不重截。"""
        # 缩略图全不相同，实际画面只有 3 种
        real = [1, 2, 1, 2, 1, 2]
        grabbed = _shot_fakes(monkeypatch, real, thumb_shots=[11, 12, 13, 14, 15, 16])

        frames, fractions = _extract_with_progress(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 1.0, 2.0]
        assert sorted(grabbed) == [0.5, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
        assert "缩略图" in caplog.text
        _assert_monotonic(fractions)
        names = sorted(p.name for p in (tmp_path / "frames").iterdir())
        assert names == ["F01.jpg", "F02.jpg", "F03.jpg"]

    def test_failed_earliest_duplicate_replaced_by_next(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """重复画面中最早的一张截图失败时，后面的相同画面顶上。"""
        _shot_fakes(monkeypatch, [1, 2, 1, 3], fail_at=lambda t: t == 1.0)

        frames, fractions = _extract_with_progress(tmp_path, 10.0)

        assert [f.t for f in frames] == [0.5, 2.0, 3.0, 4.0]
        _assert_monotonic(fractions)

    def test_failed_selected_frames_are_replaced_up_to_limit(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """入选帧失败后重新挑选递补到上限。"""
        grabbed = _shot_fakes(monkeypatch, list(range(1, 61)), fail_at=lambda t: 20 <= t <= 30)

        frames, fractions = _extract_with_progress(tmp_path, 62.0)

        assert len(frames) == 20
        assert not any(20 <= f.t <= 30 for f in frames)
        assert len(grabbed) == len(set(grabbed)), "同一时刻不重复截图"
        _assert_monotonic(fractions)

    def test_many_failures_stop_reselecting(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """大量截图失败时不会无限重选，改为逐个截图并能结束。"""
        calls = 0
        real_filter = keyframes.filter_candidates

        def counting_filter(*args: Any, **kwargs: Any) -> list[float]:
            nonlocal calls
            calls += 1
            return real_filter(*args, **kwargs)

        monkeypatch.setattr(keyframes, "filter_candidates", counting_filter)
        _shot_fakes(monkeypatch, list(range(1, 401)), fail_at=lambda t: t > 5)

        frames, fractions = _extract_with_progress(tmp_path, 402.0)

        assert [f.t for f in frames] == [1.0, 2.0, 3.0, 4.0, 5.0]
        assert calls <= 8, calls
        _assert_monotonic(fractions)

    def test_stale_candidate_files_removed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """开始时清掉残留的 _cand_*，不动其他文件。"""
        frames_dir = tmp_path / "frames"
        frames_dir.mkdir()
        for name in ("_cand_999.jpg", "_cand_ext_003.jpg", "keep.txt"):
            (frames_dir / name).write_bytes(b"x")
        _shot_fakes(monkeypatch, [1, 2])

        _extract(tmp_path, 10.0)

        assert sorted(p.name for p in frames_dir.iterdir()) == [
            "F01.jpg",
            "F02.jpg",
            "F03.jpg",
            "keep.txt",
        ]


class TestDetectionDegradation:
    def test_tempdir_unavailable(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        """临时目录创建失败：不带缩略图继续。"""
        _shot_fakes(monkeypatch, [1, 2, 3])

        def refuse(*args: Any, **kwargs: Any) -> Any:
            raise PermissionError("模拟不可写")

        monkeypatch.setattr(tempfile, "TemporaryDirectory", refuse)

        assert [f.t for f in _extract(tmp_path, 10.0)] == [0.5, 1.0, 2.0, 3.0]

    def test_tempdir_cleanup_failure_keeps_result(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """临时目录清理失败：保留检测结果。"""
        grabbed = _shot_fakes(monkeypatch, [1, 2, 1])

        class BadCleanup(tempfile.TemporaryDirectory):  # type: ignore[type-arg]
            def cleanup(self) -> None:
                super().cleanup()
                raise OSError("模拟清理失败")

        monkeypatch.setattr(tempfile, "TemporaryDirectory", BadCleanup)

        assert [f.t for f in _extract(tmp_path, 10.0)] == [0.5, 1.0, 2.0]
        assert len(grabbed) == 3, "缩略图结果仍在用"

    @pytest.mark.parametrize("error", [VidLensError, SceneTimeoutError], ids=["失败", "超时"])
    def test_retry_without_thumbnails_unless_timeout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[VidLensError]
    ) -> None:
        """带缩略图检测失败时重试一次，共用总时限；超时不重试。"""
        _install_fakes(monkeypatch, [], None)
        calls: list[tuple[bool, float]] = []

        def detect(
            path: Path,
            threshold: float,
            cancel: CancelToken | None = None,
            timeout: float | None = None,
            thumbs_path: Path | None = None,
        ) -> list[float]:
            assert timeout is not None
            calls.append((thumbs_path is not None, timeout))
            if thumbs_path is not None:
                time.sleep(0.05)
                raise error(ErrorCode.FRAMES_FAILED, "模拟")
            return [1.0, 2.0, 3.0]

        monkeypatch.setattr(keyframes, "detect_scenes", detect)

        frames = _extract(tmp_path, 10.0, max_frames=5)

        if error is SceneTimeoutError:
            assert [c[0] for c in calls] == [True]
            assert len(frames) == 5
        else:
            assert [c[0] for c in calls] == [True, False]
            assert calls[1][1] <= calls[0][1] - 0.05
            assert [f.t for f in frames] == [0.5, 1.0, 2.0, 3.0]

    def test_out_of_order_timestamps_drop_thumbnails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """时间戳乱序：返回排序后的时间并丢弃缩略图。"""
        thumbs = tmp_path / "thumbs.raw"

        class FakeProc:
            stderr: ClassVar = [
                f"[Parsed_showinfo_1 @ 0x1] [info] n:{i} pts:{t} pts_time:{t} duration:1\n"
                for i, t in enumerate((2, 1))
            ]

            def __init__(self, *args: Any, **kwargs: Any) -> None:
                thumbs.write_bytes(b"x" * 2 * _THUMB_BYTES)

            def poll(self) -> int:
                return 0

        monkeypatch.setattr(ffmpeg, "_single_av_stream", lambda p: True)
        monkeypatch.setattr(subprocess, "Popen", FakeProc)

        assert detect_scenes(tmp_path / "v.mp4", 0.3, thumbs_path=thumbs) == [1.0, 2.0]
        assert not thumbs.exists()


def _old_detect(video: Path) -> list[float]:
    """origin/main 的检测命令。"""
    result = subprocess.run(
        ["ffmpeg", "-i", str(video), "-vf", "select='gt(scene,0.3)',showinfo", "-f", "null", "-"],
        check=True,
        capture_output=True,
        text=True,
    )
    return [float(x) for x in re.findall(r"pts_time:([\d.]+)", result.stderr)]


def _generate_offset_ts(tmp_path: Path, audio_tracks: int = 1) -> Path:
    """视频起始时间比音频晚 2 秒、关键帧稀疏的 TS（-ss 常截到别的画面）。"""
    video = tmp_path / "v.mp4"
    _generate_still_sequence(tmp_path, video, [(i % 3, 1.0) for i in range(8)])
    output = tmp_path / f"offset{audio_tracks}.ts"
    cmd = ["ffmpeg", "-y", "-itsoffset", "2", "-i", str(video)]
    cmd += ["-f", "lavfi", "-i", "sine=duration=10", "-map", "0:v"]
    cmd += ["-map", "1:a"] * audio_tracks
    cmd += ["-c:v", "libx264", "-g", "25", "-keyint_min", "25", "-sc_threshold", "0"]
    cmd += ["-c:a", "aac", str(output)]
    subprocess.run(cmd, check=True, capture_output=True)
    return output


@pytest.mark.skipif(not _has_ffmpeg(), reason="需要 ffmpeg/ffprobe")
class TestMatchesOldBehaviour:
    @pytest.mark.parametrize("audio_tracks", [1, 2])
    def test_times_equal_old_command(self, tmp_path: Path, audio_tracks: int) -> None:
        """音视频起始时间不同：切换时间与旧命令一致。"""
        video = _generate_offset_ts(tmp_path, audio_tracks)
        thumbs = tmp_path / "thumbs.raw"

        times = detect_scenes(video, 0.3, thumbs_path=thumbs)

        assert times == _old_detect(video)
        if audio_tracks == 1:
            assert thumbs.stat().st_size == len(times) * _THUMB_BYTES
        else:
            assert not thumbs.exists(), "多音轨无法保证选流一致，不输出缩略图"

    def test_offset_ts_frames_equal_grab_all(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        """截图画面与缩略图对不上的 TS：产出与不用缩略图时一致。"""
        video = _generate_offset_ts(tmp_path)

        def run(name: str) -> list[tuple[float, bytes]]:
            frames = FfmpegFrameExtractor(Settings()).extract(
                video, tmp_path / name, None, _noop_progress, CancelToken()
            )
            return [(f.t, (tmp_path / f.path).read_bytes()) for f in frames]

        new = run("new")
        assert "画面不符" in caplog.text
        monkeypatch.setattr(keyframes, "_thumbnail_hashes", lambda *a: None)

        assert new == run("old")

    def test_cancel_kills_child_process(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """取消后 ffmpeg 子进程已退出。"""
        video = tmp_path / "long.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=25:duration=30",
                "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video),
            ],
            check=True,
            capture_output=True,
        )  # fmt: skip
        procs: list[subprocess.Popen[str]] = []
        real_popen = subprocess.Popen

        def recording_popen(*args: Any, **kwargs: Any) -> subprocess.Popen[str]:
            proc = real_popen(*args, **kwargs)
            if args[0][0] == "ffmpeg":
                procs.append(proc)
            return proc

        monkeypatch.setattr(subprocess, "Popen", recording_popen)
        cancel = CancelToken()
        cancel.cancel()

        with pytest.raises(JobCancelled):
            detect_scenes(video, 0.3, cancel=cancel, thumbs_path=tmp_path / "t.raw")

        exited = [p.poll() is not None for p in procs]
        for p in procs:
            p.kill()
            p.wait()
        assert exited == [True]
