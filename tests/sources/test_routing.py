"""测试 sources/routing.py：RoutingSource 平台分派。

Spec 场景覆盖（analysis-jobs spec.md）：
- 已注册平台（YOUTUBE/LOCAL）→ 分派给对应 VideoSource
- 未注册平台 → VidLensError(UNSUPPORTED_URL)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
)
from vidlens.sources.routing import RoutingSource

# ── 假 VideoSource ─────────────────────────────────────────────────────────


class FakeSource:
    def __init__(self, name: str, video_path: Path | None = None) -> None:
        self.name = name
        self._video_path = video_path
        self.resolve_called_with: ResolvedLink | None = None
        self.download_called_with: VideoMeta | None = None

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        self.resolve_called_with = link
        return VideoMeta(
            url=link.url,
            platform=link.platform,
            title=f"来自 {self.name}",
        )

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        self.download_called_with = meta
        p = dest_dir / "video.mp4"
        p.write_bytes(b"fake")
        return DownloadedMedia(video_path=p)


# ── resolve 分派测试 ───────────────────────────────────────────────────────


def test_routing_dispatches_resolve_to_youtube() -> None:
    yt = FakeSource("youtube")
    local = FakeSource("local")
    router = RoutingSource({Platform.YOUTUBE: yt, Platform.LOCAL: local})

    link = ResolvedLink(url="https://www.youtube.com/watch?v=abc", platform=Platform.YOUTUBE)
    meta = router.resolve(link)

    assert meta.title == "来自 youtube"
    assert yt.resolve_called_with is link
    assert local.resolve_called_with is None


def test_routing_dispatches_resolve_to_local() -> None:
    yt = FakeSource("youtube")
    local = FakeSource("local")
    router = RoutingSource({Platform.YOUTUBE: yt, Platform.LOCAL: local})

    link = ResolvedLink(url="local:test.mp4", platform=Platform.LOCAL)
    meta = router.resolve(link)

    assert meta.title == "来自 local"
    assert local.resolve_called_with is link


def test_routing_resolve_unknown_platform_raises() -> None:
    router = RoutingSource({Platform.YOUTUBE: FakeSource("yt")})
    link = ResolvedLink(url="local:test.mp4", platform=Platform.LOCAL)

    with pytest.raises(VidLensError) as exc_info:
        router.resolve(link)
    assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL


# ── download 分派测试 ──────────────────────────────────────────────────────


def test_routing_dispatches_download(tmp_path: Path) -> None:
    yt = FakeSource("youtube")
    router = RoutingSource({Platform.YOUTUBE: yt})

    meta = VideoMeta(url="https://www.youtube.com/watch?v=abc", platform=Platform.YOUTUBE)
    result = router.download(meta, tmp_path, lambda f, m: None, CancelToken())

    assert yt.download_called_with is meta
    assert result.video_path.name == "video.mp4"


def test_routing_download_unknown_platform_raises(tmp_path: Path) -> None:
    router = RoutingSource({Platform.YOUTUBE: FakeSource("yt")})
    meta = VideoMeta(url="local:test.mp4", platform=Platform.LOCAL)

    with pytest.raises(VidLensError) as exc_info:
        router.download(meta, tmp_path, lambda f, m: None, CancelToken())
    assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
