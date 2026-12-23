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
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from vidlens.config import Settings
from vidlens.errors import ErrorCode, JobCancelled, VidLensError
from vidlens.media.ffmpeg import (
    THUMB_SIZE,
    SceneTimeoutError,
    detect_scenes,
    grab_frame,
    probe_duration,
)
from vidlens.models import CancelToken, Frame, ProgressCallback

logger = logging.getLogger(__name__)

# 感知哈希去重的默认汉明距离阈值
HASH_DISTANCE_THRESHOLD = 6

# 缩略图与实际截图哈希的最大容许距离。实测同一画面最大为 6（64×64 缩略图对
# 1280 截图），不同画面通常在 20 以上；phash 距离为偶数，取 6 之上的下一档。
THUMB_MATCH_TOLERANCE = 8

# 截图失败后最多重新挑选的轮数，超过则改为逐个截图（上万候选时每轮去重耗时数秒）
_MAX_RESELECT_ROUNDS = 5

# 场景检测超时：max(120, 时长 × 0.5)，上限 1800 秒
_SCENE_TIMEOUT_MIN = 120.0
_SCENE_TIMEOUT_MAX = 1800.0
_SCENE_TIMEOUT_FACTOR = 0.5


def hamming_distance(a: int, b: int) -> int:
    """两个整数哈希的汉明距离。"""
    return (a ^ b).bit_count()


def _phash(image: Any) -> int:
    """PIL 图像的感知哈希，转成整数以便快速比较。"""
    import imagehash

    return int(str(imagehash.phash(image)), 16)


def _file_phash(path: Path) -> int | None:
    """图片文件的感知哈希；无法计算时返回 None（去重时始终保留）。"""
    try:
        from PIL import Image

        with Image.open(path) as image:
            return _phash(image)
    except Exception:
        return None


def _thumbnail_hashes(path: Path, count: int, cancel: CancelToken) -> list[int] | None:
    """读取缩略图并逐张计算哈希；缺失、大小或数量对不上时返回 None。"""
    size = THUMB_SIZE * THUMB_SIZE
    try:
        from PIL import Image

        actual = path.stat().st_size
        if actual != count * size:
            logger.warning(
                "缩略图大小与切换点数量不符（%d 字节，%d 个切换点），改为逐个截图",
                actual,
                count,
            )
            return None
        hashes: list[int] = []
        with path.open("rb") as f:
            for _ in range(count):
                cancel.raise_if_cancelled()
                image = Image.frombytes("L", (THUMB_SIZE, THUMB_SIZE), f.read(size))
                hashes.append(_phash(image))
        return hashes
    except JobCancelled:
        raise
    except FileNotFoundError:
        logger.warning("没有缩略图（多音轨或多视频流的文件属正常），改为逐个截图")
        return None
    except Exception as exc:
        logger.warning("缩略图不可用，改为逐个截图：%s", exc)
        return None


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
    cancel: CancelToken | None = None,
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
    cancel:
        去重循环中检查取消信号。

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
        kept_hashes: list[Any] = []
        # 整数哈希的汉明距离直接内联比较：上万个切换点时函数调用开销明显
        fast = distance_fn is hamming_distance
        for i, h in enumerate(candidate_hashes):
            if cancel is not None:
                cancel.raise_if_cancelled()
            if h is None:
                kept_indices.append(i)
                continue
            is_dup = False
            for kept_h in kept_hashes:
                distance = (h ^ kept_h).bit_count() if fast else _dist(h, kept_h)
                if distance <= HASH_DISTANCE_THRESHOLD:
                    is_dup = True
                    break
            if not is_dup:
                kept_indices.append(i)
                kept_hashes.append(h)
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

        # 2. 场景检测（支持超时动态化与取消），同时输出缩略图到临时目录
        fallback_msg: str | None = None
        thumb_hashes: list[int] | None = None

        try:
            cancel.raise_if_cancelled()
            scene_times, thumb_hashes = self._detect(video_path, duration, cancel, detect_fn)
        except JobCancelled:
            raise
        except VidLensError as exc:
            # 场景检测失败（含超时）→ 降级到均匀采样
            logger.warning("场景检测失败，降级到均匀采样：%s", exc.message)
            timed_out = isinstance(exc, SceneTimeoutError) or "超时" in exc.message
            fallback_msg = f"场景检测{'超时' if timed_out else '失败'}，已改为均匀截图"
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

        # 切换点的缩略图哈希按时间索引。晚于夹紧上限的切换点，截图时刻在切换之前，
        # 缩略图不代表该画面，不登记，先截图再算哈希。
        hashes_by_time: dict[float, int] = {}
        if thumb_hashes is not None:
            for t, h in zip(scene_times, thumb_hashes, strict=True):
                if t <= clamp_limit:
                    hashes_by_time.setdefault(t, h)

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
            thumb_hashes=hashes_by_time,
        )

    def _detect(
        self,
        video_path: Path,
        duration: float,
        cancel: CancelToken,
        detect_fn: DetectFn | None,
    ) -> tuple[list[float], list[int] | None]:
        """场景检测并读取缩略图哈希；缩略图出任何问题都退回无缩略图检测。"""
        deadline = time.monotonic() + _scene_timeout(duration)
        threshold = self._settings.scene_threshold

        def _run(thumbs_path: Path | None) -> list[float]:
            remaining = max(0.0, deadline - time.monotonic())
            if detect_fn is not None:
                return detect_fn(video_path, threshold, cancel, remaining)
            return detect_scenes(
                video_path, threshold, cancel=cancel, timeout=remaining, thumbs_path=thumbs_path
            )

        try:
            tmp = tempfile.TemporaryDirectory(prefix="vidlens-thumbs-")
        except OSError as exc:
            logger.warning("无法创建缩略图临时目录，改为逐个截图：%s", exc)
            return _run(None), None

        try:
            thumbs_path = Path(tmp.name) / "thumbs.raw"
            try:
                scene_times = _run(thumbs_path)
            except SceneTimeoutError:
                raise
            except VidLensError as exc:
                if time.monotonic() >= deadline:
                    raise
                logger.warning("带缩略图的场景检测失败，不带缩略图重试：%s", exc.message)
                return _run(None), None
            if not scene_times:
                return scene_times, None
            return scene_times, _thumbnail_hashes(thumbs_path, len(scene_times), cancel)
        finally:
            try:
                tmp.cleanup()
            except OSError as exc:
                logger.warning("清理缩略图临时目录失败：%s", exc)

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
        thumb_hashes: dict[float, int] | None = None,
    ) -> list[Frame]:
        """内部方法：允许注入 grab_fn 以便测试。

        实现哈希去重、截图、文件重命名、Frame 生成。
        ``thumb_hashes``（时间 → 缩略图哈希）覆盖到的候选先去重挑选、入选后才截图；
        其余候选先截图再算哈希。缩略图不可用，或与实际截图对不上时，逐个截图。
        截图失败的候选被剔除（记日志）并重新挑选；若最终 0 张截图则抛 FRAMES_FAILED。
        """
        actual_grab: GrabFn = grab_fn or (
            lambda p, t, o, me: grab_frame(p, t, o, me, cancel=cancel)
        )
        clamp_limit = max(0.0, duration - 0.1)
        known = thumb_hashes or {}

        # 上次中途退出残留的候选文件
        for stale in frames_dir.glob("_cand_*"):
            with contextlib.suppress(OSError):
                stale.unlink()

        # 成功截图的时间 → 路径
        grabbed: dict[float, Path] = {}
        names = {t: f"_cand_{i:03d}.jpg" for i, t in enumerate(candidates)}

        last_failure = ""

        def _grab(t: float, name: str) -> bool:
            nonlocal last_failure
            cancel.raise_if_cancelled()
            cand_path = frames_dir / name
            try:
                actual_grab(video_path, t, cand_path, 1280)
            except (VidLensError, OSError) as exc:
                logger.warning("截图失败，跳过 t=%.3f：%s", t, exc)
                # OSError 的文本带本机路径，只取系统说明
                text = exc.message if isinstance(exc, VidLensError) else exc.strerror
                last_failure = f"：{text}" if text else ""
                return False
            if not cand_path.exists():
                logger.warning("grab_frame 未抛异常但文件不存在，跳过 t=%.3f", t)
                last_failure = "：ffmpeg 未生成截图"
                return False
            grabbed[t] = cand_path
            return True

        unhashed_count = sum(t not in known for t in candidates)
        total = unhashed_count + min(self._settings.max_frames, len(candidates) - unhashed_count)
        done = 0
        fraction = 0.0

        def _report() -> None:
            nonlocal done, fraction
            done += 1
            # 递补会使实际次数超出预估，进度只增不减
            fraction = max(fraction, done / (max(total, done) + 1))
            progress(fraction, "正在截取关键帧…")

        # 可参与挑选的候选（时间 → 哈希），按时间排序；截图失败的从中移除
        pool: dict[float, int | None] = {}

        def _grab_and_hash(t: float) -> None:
            if _grab(t, names[t]):
                pool[t] = _file_phash(grabbed[t])
            else:
                pool.pop(t, None)
            _report()

        def _grab_all() -> None:
            """放弃缩略图：其余候选逐个截图，全部改用真实哈希。"""
            nonlocal total
            total = done + sum(t not in grabbed for t in pool)
            for t in list(pool):
                if t in grabbed:
                    pool[t] = _file_phash(grabbed[t])
                else:
                    _grab_and_hash(t)

        # 4. 没有缩略图的候选（开头帧、补足帧，或缩略图不可用）先截图再算哈希
        for t in candidates:
            cancel.raise_if_cancelled()
            if t in known:
                pool[t] = known[t]
            else:
                _grab_and_hash(t)

        # 5. 感知哈希去重与数量挑选，只为入选的时间点截图；失败或对不上时重新挑选
        _min_keep = min_keep if min_keep is not None else min(3, self._settings.max_frames)
        trusted = bool(known)
        failed_rounds = 0
        while True:
            selected = filter_candidates(
                list(pool),
                self._settings.max_frames,
                candidate_hashes=list(pool.values()),
                distance_fn=hamming_distance,
                min_keep=_min_keep,
                cancel=cancel,
            )
            failed = mismatched = False
            for t in selected:
                if t in grabbed:
                    continue
                ok = _grab(t, names[t])
                _report()
                if not ok:
                    del pool[t]
                    failed = True
                    continue
                if trusted:
                    actual = _file_phash(grabbed[t])
                    if actual is None or hamming_distance(actual, known[t]) > THUMB_MATCH_TOLERANCE:
                        logger.warning("t=%.3f 的截图与缩略图画面不符，改为逐个截图", t)
                        mismatched = True
                        break
            failed_rounds += failed
            if trusted and (mismatched or failed_rounds > _MAX_RESELECT_ROUNDS):
                trusted = False
                _grab_all()
            elif not failed:
                break

        final_times = [t for t in selected if t in grabbed]

        # 若截图失败过多且不足 min(3, max_frames)，尝试均匀补足
        supplement_min = min(3, self._settings.max_frames)
        if len(final_times) < supplement_min:
            existing_set = set(final_times)
            extras = _uniform_sample(duration, supplement_min * 2, existing_set, min_gap=0.5)
            for idx, t in enumerate(extras):
                if len(final_times) >= supplement_min:
                    break
                t_clamped = min(t, clamp_limit)
                if t_clamped not in final_times and _grab(t_clamped, f"_cand_ext_{idx:03d}.jpg"):
                    final_times.append(t_clamped)

        if not final_times:
            raise VidLensError(
                ErrorCode.FRAMES_FAILED, f"所有帧截图均失败，无法提取关键帧{last_failure}"
            )

        # 6. 重命名入选文件；删除未入选的文件
        frames: list[Frame] = []
        selected_paths: set[Path] = set()

        for rank, t in enumerate(sorted(final_times), start=1):
            frame_id = f"F{rank:02d}"
            out_name = f"{frame_id}.jpg"
            out_path = frames_dir / out_name
            cand = grabbed.get(t)
            if cand is not None and cand.exists():
                try:
                    cand.rename(out_path)
                    selected_paths.add(out_path)
                except OSError:
                    selected_paths.add(out_path)
                relative_path = f"{frames_dir.name}/{out_name}"
                frames.append(Frame(id=frame_id, t=t, path=relative_path))

        # 删除未入选的候选文件
        for cand in grabbed.values():
            if cand not in selected_paths and cand.exists():
                with contextlib.suppress(OSError):
                    os.remove(cand)

        progress(1.0, "关键帧提取完成")
        return frames
