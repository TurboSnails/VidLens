"""关键帧选取逻辑。

纯函数（``compute_candidate_times``、``filter_candidates``）
+ ffmpeg 执行器（``FfmpegFrameExtractor``）。

设计原则：
- ``compute_candidate_times``：开头帧 + 均匀补足，不依赖图像，可单元测试。
- ``filter_candidates``：感知哈希去重 + 数量上限，哈希注入，可单元测试。
- ``FfmpegFrameExtractor``：组合两者并调用 ffmpeg 完成实际截图。
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vidlens.config import Settings
from vidlens.errors import ErrorCode, VidLensError
from vidlens.media.ffmpeg import detect_scenes, grab_frame, probe_duration
from vidlens.models import CancelToken, Frame, ProgressCallback

# 感知哈希去重的默认汉明距离阈值
HASH_DISTANCE_THRESHOLD = 6


def _uniform_sample(
    duration: float, count: int, exclude: set[float], min_gap: float = 1.0
) -> list[float]:
    """在 (0, duration] 区间均匀采样 ``count`` 个时间点，避免与 exclude 中的点太近。

    先计算理想的均匀间隔采样点，过滤掉与 exclude 点太近的；
    若筛选后不足，再加密采样补足。
    """
    if count <= 0 or duration <= 0:
        return []

    result: list[float] = []
    all_exclude = set(exclude)

    def _ok(t: float) -> bool:
        return all(abs(t - e) > min_gap for e in all_exclude) and all(
            abs(t - r) > min_gap for r in result
        )

    # 第一轮：count+1 段均匀布点
    step = duration / (count + 1)
    for i in range(count):
        t = step * (i + 1)
        if _ok(t):
            result.append(t)

    # 第二轮：若不足，加密采样补足
    if len(result) < count:
        more_steps = count * 6
        for i in range(1, more_steps + 1):
            if len(result) >= count:
                break
            t = duration * i / (more_steps + 1)
            if _ok(t):
                result.append(t)

    return sorted(result)


def compute_candidate_times(
    scene_times: list[float],
    duration: float,
    max_frames: int,
) -> list[float]:
    """根据场景切换时间计算候选帧时间列表。

    逻辑：
    1. 开头帧 = max(0.5, duration × 0.02)，但不超过 duration。
    2. 候选 = 场景切换时间 + 开头帧。
    3. 候选不足 min(3, max_frames) 时均匀采样补足；视频太短取不到时不强求。

    返回按时间排序的候选列表。
    """
    if duration <= 0:
        return []

    # 1. 开头帧
    head_t = max(0.5, duration * 0.02)
    head_t = min(head_t, duration)

    # 2. 候选（去重）
    candidate_set: set[float] = set(scene_times)
    candidate_set.add(head_t)
    candidates = sorted(candidate_set)

    # 3. 补足
    target_min = min(3, max_frames)
    if len(candidates) < target_min:
        need = target_min - len(candidates)
        extras = _uniform_sample(duration, need, candidate_set, min_gap=1.0)
        candidates = sorted(candidates + extras)

    return candidates


def filter_candidates(
    candidates: list[float],
    max_frames: int,
    *,
    candidate_hashes: list[Any] | None = None,
    distance_fn: Callable[[Any, Any], int] | None = None,
    min_keep: int = 0,
) -> list[float]:
    """对候选时间列表做感知哈希去重，然后按上限挑选。

    参数
    ----
    candidates:
        已排序的候选时间列表。
    max_frames:
        最终帧数量上限。
    candidate_hashes:
        与 ``candidates`` 一一对应的感知哈希值；None 表示跳过去重步骤。
        哈希值为 None 的帧视为不可哈希，始终保留。
    distance_fn:
        ``(hash_a, hash_b) -> int``，计算汉明距离；None 时用 ``abs(int(a - b))``。
    min_keep:
        去重后至少保留的帧数（默认 0）。若去重后数量 < min_keep，
        从原始候选中均匀补选（即使与已保留帧视觉相似），确保最终不少于 min_keep。

    返回按时间排序的最终帧时间列表。
    """
    result = list(candidates)

    # 4. 感知哈希去重
    if candidate_hashes is not None and len(result) > 1:
        assert len(candidate_hashes) == len(result), (
            f"candidate_hashes 长度 {len(candidate_hashes)} != candidates 长度 {len(result)}"
        )

        def _dist(a: Any, b: Any) -> int:
            if distance_fn is not None:
                return distance_fn(a, b)
            return abs(int(a - b))

        kept_indices: list[int] = []
        for i, h in enumerate(candidate_hashes):
            if h is None:
                kept_indices.append(i)
                continue
            is_dup = False
            for j in kept_indices:
                kept_h = candidate_hashes[j]
                if kept_h is None:
                    continue
                if _dist(h, kept_h) <= HASH_DISTANCE_THRESHOLD:
                    is_dup = True
                    break
            if not is_dup:
                kept_indices.append(i)
        result = [candidates[i] for i in kept_indices]

        # 若去重后数量不足 min_keep，从原始候选中均匀补选
        if len(result) < min_keep and len(candidates) >= min_keep:
            need = min_keep - len(result)
            remaining = [t for t in candidates if t not in set(result)]
            if remaining:
                step = max(1, len(remaining) // (need + 1))
                extra = [
                    remaining[step * (i + 1) - 1]
                    for i in range(need)
                    if step * (i + 1) - 1 < len(remaining)
                ]
                result = sorted(set(result) | set(extra))

    # 5. 数量上限：均匀挑选，覆盖头尾
    if len(result) > max_frames:
        if max_frames == 1:
            result = [result[0]]
        else:
            stepf = (len(result) - 1) / (max_frames - 1)
            indices: set[int] = {round(stepf * i) for i in range(max_frames)}
            indices.add(0)
            indices.add(len(result) - 1)
            sorted_indices = sorted(indices)[:max_frames]
            result = [result[i] for i in sorted_indices]

    return sorted(result)


class FfmpegFrameExtractor:
    """实现 ``stages.FrameExtractor``，使用 ffmpeg 完成实际截图。"""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    def extract(
        self,
        video_path: Path,
        frames_dir: Path,
        duration_s: float | None,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> list[Frame]:
        """截关键帧并返回 Frame 列表。"""
        frames_dir.mkdir(parents=True, exist_ok=True)

        # 1. 确定时长
        duration = duration_s
        if duration is None:
            duration = probe_duration(video_path)
        if duration is None or duration <= 0:
            raise VidLensError(ErrorCode.FRAMES_FAILED, "无法获取视频时长")

        # 2. 场景检测
        try:
            scene_times = detect_scenes(video_path, self._settings.scene_threshold)
        except VidLensError:
            scene_times = []

        # 3. 计算候选时间（纯函数）
        candidates = compute_candidate_times(scene_times, duration, self._settings.max_frames)

        # 4. 逐个截图到 _cand_XXX.jpg
        cand_paths: list[Path] = []
        total = len(candidates)
        for idx, t in enumerate(candidates):
            cancel.raise_if_cancelled()
            cand_path = frames_dir / f"_cand_{idx:03d}.jpg"
            try:
                grab_frame(video_path, t, cand_path)
            except VidLensError:
                # 截图失败则放入 None 占位（路径不存在）
                cand_paths.append(cand_path)
                continue
            cand_paths.append(cand_path)
            progress((idx + 1) / (total + 1), "正在截取关键帧…")

        # 5. 感知哈希去重
        try:
            import imagehash
            from PIL import Image

            hashes: list[Any] = []
            for cp in cand_paths:
                if cp.exists():
                    try:
                        hashes.append(imagehash.phash(Image.open(cp)))
                    except Exception:
                        hashes.append(None)
                else:
                    hashes.append(None)

            min_keep = min(3, self._settings.max_frames)
            final_times = filter_candidates(
                candidates,
                self._settings.max_frames,
                candidate_hashes=hashes,
                distance_fn=lambda a, b: int(a - b),
                min_keep=min_keep,
            )
        except Exception:
            # 去重失败时退化
            final_times = filter_candidates(candidates, self._settings.max_frames)

        # 6. 确定最终帧路径（通过时间反查候选路径）
        time_to_path: dict[float, Path] = {
            t: cand_paths[i] for i, t in enumerate(candidates) if i < len(cand_paths)
        }

        # 7. 重命名入选文件；删除未入选的候选文件
        frames: list[Frame] = []
        selected_cand_paths: set[Path] = set()

        for rank, t in enumerate(sorted(final_times), start=1):
            # 编号两位数，超过 99 时自然扩展
            frame_id = f"F{rank:02d}"
            out_name = f"{frame_id}.jpg"
            out_path = frames_dir / out_name
            cand = time_to_path.get(t)
            if cand is not None and cand.exists():
                try:
                    cand.rename(out_path)
                    selected_cand_paths.add(out_path)
                except OSError:
                    selected_cand_paths.add(out_path)

            relative_path = f"{frames_dir.name}/{out_name}"
            frames.append(Frame(id=frame_id, t=t, path=relative_path))

        # 删除未入选的候选文件
        for cand in cand_paths:
            if cand not in selected_cand_paths and cand.exists():
                with contextlib.suppress(OSError):
                    os.remove(cand)

        progress(1.0, "关键帧提取完成")
        return frames
