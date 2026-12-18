"""按平台分派的 VideoSource 路由器。

RoutingSource 包装多个 VideoSource 实现，根据 link/meta 的平台字段转发调用。
unknown platform → VidLensError(UNSUPPORTED_URL)。

装配见 vidlens/wiring.py。
"""

from __future__ import annotations

from pathlib import Path

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
)
from vidlens.stages import VideoSource


class RoutingSource:
    """根据平台把 resolve / download 调用分派给对应的 VideoSource。"""

    def __init__(self, mapping: dict[Platform, VideoSource]) -> None:
        self._mapping = mapping

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        source = self._mapping.get(link.platform)
        if source is None:
            raise VidLensError(
                ErrorCode.UNSUPPORTED_URL,
                f"未知平台 {link.platform}，无法处理该来源",
            )
        return source.resolve(link)

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        source = self._mapping.get(meta.platform)
        if source is None:
            raise VidLensError(
                ErrorCode.UNSUPPORTED_URL,
                f"未知平台 {meta.platform}，无法处理该来源",
            )
        return source.download(meta, dest_dir, progress, cancel)
