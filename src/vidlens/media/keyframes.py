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
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.media.ffmpeg import detect_scenes, grab_frame, probe_duration
from vidlens.models import CancelToken, Frame, ProgressCallback

logger = logging.getLogger(__name__)

# 感知哈希去重的默认汉明距离阈值
HASH_DISTANCE_THRESHOLD = 6

# 场景检测超时：max(120, 时长 × 0.5)，上限 1800 秒
_SCENE_TIMEOUT_MIN = 120.0
_SCENE_TIMEOUT_MAX = 1800.0
_SCENE_TIMEOUT_FACTOR = 0.5


def _scene_timeout(duration: float) -> float:
    """根据视频时长计算场景检测超时（秒）。"""
    return min(_SCENE_TIMEOUT_MAX, max(_SCENE_TIMEOUT_MIN, duration * _SCENE_TIMEOUT_FACTOR))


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


# ---------------------------------------------------------------------------
# GrabFn type alias（方便测试注入）
# ---------------------------------------------------------------------------

GrabFn = Callable[[Path, float, Path, int], None]
DetectFn = Callable[[Path, float, "CancelToken | None", "float | None"], list[float]]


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

        return self._extract_with_detect(
            video_path=video_path,
            frames_dir=frames_dir,
            duration=duration,
            progress=progress,
            cancel=cancel,
            detect_fn=None,
        )

    def _extract_with_detect(
        self,
        video_path: Path,
        frames_dir: Path,
        duration: float,
        progress: ProgressCallback,
        cancel: CancelToken,
        detect_fn: DetectFn | None,
    ) -> list[Frame]:
        """内部方法：允许注入 detect_fn 以便测试。"""
        frames_dir.mkdir(parents=True, exist_ok=True)

        # 2. 场景检测（支持超时动态化与取消）
        actual_detect = detect_fn or (
            lambda p, thr, c, to: detect_scenes(p, thr, cancel=c, timeout=to)
        )
        scene_timeout = _scene_timeout(duration)
        fallback_msg: str | None = None

        try:
            cancel.raise_if_cancelled()
            scene_times = actual_detect(
                video_path, self._settings.scene_threshold, cancel, scene_timeout
            )
        except JobCancelled:
            raise
        except VidLensError as exc:
            # 场景检测失败（含超时）→ 降级到均匀采样
            logger.warning("场景检测失败，降级到均匀采样：%s", exc.message)
            reason = "超时" if "超时" in exc.message else "失败"
            fallback_msg = f"场景检测{reason}，已改为均匀截图"
            scene_times = []

        # 3. 计算候选时间（纯函数）
        if fallback_msg:
            # 超时降级：均匀采样 max_frames 个
            progress(0.0, fallback_msg)
            count = self._settings.max_frames
            candidates = _uniform_sample(duration, count, set(), min_gap=0.1)
            if not candidates:
                # 极短视频无法采样足够多
                head_t = min(max(0.5, duration * 0.02), duration)
                candidates = [head_t]
        else:
            candidates = compute_candidate_times(scene_times, duration, self._settings.max_frames)

        # 4. 夹紧时间：所有候选不能超过 duration - 0.1
        clamp_limit = max(0.0, duration - 0.1)
        candidates = [min(t, clamp_limit) for t in candidates]
        # 去重（夹紧后可能产生重复）
        seen_t: set[float] = set()
        deduped: list[float] = []
        for t in candidates:
            if t not in seen_t:
                seen_t.add(t)
                deduped.append(t)
        candidates = sorted(deduped)

        # 超时降级时保留全部 max_frames；正常时至少保留 3
        if fallback_msg:
            grab_min_keep = self._settings.max_frames
        else:
            grab_min_keep = min(3, self._settings.max_frames)

        return self._extract_with_grab(
            candidates=candidates,
            duration=duration,
            video_path=video_path,
            frames_dir=frames_dir,
            progress=progress,
            cancel=cancel,
            grab_fn=None,
            min_keep=grab_min_keep,
        )

    def _extract_with_grab(
        self,
        candidates: list[float],
        duration: float,
        video_path: Path,
        frames_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
        grab_fn: GrabFn | None,
        min_keep: int | None = None,
    ) -> list[Frame]:
        """内部方法：允许注入 grab_fn 以便测试。

        实现截图、哈希去重、文件重命名、Frame 生成。
        截图失败的候选被剔除（记日志）；若最终 0 张截图则抛 FRAMES_FAILED。
        """
        actual_grab: GrabFn = grab_fn or (
            lambda p, t, o, me: grab_frame(p, t, o, me, cancel=cancel)
        )
        clamp_limit = max(0.0, duration - 0.1)

        # 4. 逐个截图到 _cand_XXX.jpg
        # 成功的候选（时间 → 路径）
        good_times: list[float] = []
        good_paths: list[Path] = []
        total = len(candidates)

        for idx, t in enumerate(candidates):
            cancel.raise_if_cancelled()
            cand_path = frames_dir / f"_cand_{idx:03d}.jpg"
            try:
                actual_grab(video_path, t, cand_path, 1280)
                if cand_path.exists():
                    good_times.append(t)
                    good_paths.append(cand_path)
                else:
                    logger.warning("grab_frame 未抛异常但文件不存在，跳过 t=%.3f", t)
            except (VidLensError, OSError) as exc:
                logger.warning("截图失败，跳过 t=%.3f：%s", t, exc)
            progress((idx + 1) / (total + 1), "正在截取关键帧…")

        # 若截图失败过多且不足 min(3, max_frames)，尝试均匀补足
        supplement_min = min(3, self._settings.max_frames)
        if len(good_times) < supplement_min:
            existing_set = set(good_times)
            extras = _uniform_sample(duration, supplement_min * 2, existing_set, min_gap=0.5)
            for t in extras:
                if len(good_times) >= supplement_min:
                    break
                t_clamped = min(t, clamp_limit)
                idx = len(good_times) + len(candidates)
                cand_path = frames_dir / f"_cand_ext_{idx:03d}.jpg"
                try:
                    actual_grab(video_path, t_clamped, cand_path, 1280)
                    if cand_path.exists():
                        good_times.append(t_clamped)
                        good_paths.append(cand_path)
                except (VidLensError, OSError) as exc:
                    logger.warning("补足截图失败，跳过 t=%.3f：%s", t_clamped, exc)

        if not good_times:
            raise VidLensError(ErrorCode.FRAMES_FAILED, "所有帧截图均失败，无法提取关键帧")

        # 5. 感知哈希去重（仅对成功截图）
        try:
            import imagehash
            from PIL import Image

            hashes: list[Any] = []
            for cp in good_paths:
                try:
                    hashes.append(imagehash.phash(Image.open(cp)))
                except Exception:
                    hashes.append(None)

            _min_keep = min_keep if min_keep is not None else min(3, self._settings.max_frames)
            final_times = filter_candidates(
                good_times,
                self._settings.max_frames,
                candidate_hashes=hashes,
                distance_fn=lambda a, b: int(a - b),
                min_keep=_min_keep,
            )
        except Exception:
            # 去重失败时退化
            final_times = filter_candidates(good_times, self._settings.max_frames)

        # 6. 确定最终帧路径（通过时间反查）
        time_to_path: dict[float, Path] = {
            t: good_paths[i] for i, t in enumerate(good_times) if i < len(good_paths)
        }

        # 7. 重命名入选文件；删除未入选的文件
        frames: list[Frame] = []
        selected_paths: set[Path] = set()

        for rank, t in enumerate(sorted(final_times), start=1):
            frame_id = f"F{rank:02d}"
            out_name = f"{frame_id}.jpg"
            out_path = frames_dir / out_name
            cand = time_to_path.get(t)
            if cand is not None and cand.exists():
                try:
                    cand.rename(out_path)
                    selected_paths.add(out_path)
                except OSError:
                    selected_paths.add(out_path)
                relative_path = f"{frames_dir.name}/{out_name}"
                frames.append(Frame(id=frame_id, t=t, path=relative_path))

        # 删除未入选的候选文件
        all_cand_paths = list(time_to_path.values())
        for cand in all_cand_paths:
            if cand not in selected_paths and cand.exists():
                with contextlib.suppress(OSError):
                    os.remove(cand)

        progress(1.0, "关键帧提取完成")
        return frames
