"""YouTube 平台处理器。"""

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from vidlens.models import Platform
from vidlens.sources.base import register

# YouTube 视频 ID 格式：11 位字母数字及 - _
_YT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


class _YouTubeHandler:
    def __init__(self) -> None:
        self.platform = Platform.YOUTUBE
        self.domains: frozenset[str] = frozenset(
            {
                "youtube.com",
                "www.youtube.com",
                "m.youtube.com",
                "music.youtube.com",
                "youtu.be",
            }
        )
        self.extractor_names: list[str] = ["youtube"]
        self.extra_extractors: list[Any] = []

    def normalize(self, url: str) -> str | None:
        """提取视频 ID 并规范化为 https://www.youtube.com/watch?v=<ID>。

        支持 watch?v=、/shorts/、/live/、youtu.be/。
        频道页、播放列表等返回 None。
        """
        parts = urlsplit(url)
        host = parts.netloc.lower().split(":")[0]
        if host not in self.domains:
            return None

        video_id: str | None = None

        if host == "youtu.be":
            # youtu.be/<ID>
            path = parts.path.lstrip("/").split("/")[0]
            if _YT_ID_RE.match(path):
                video_id = path
        else:
            path = parts.path.rstrip("/")
            # /watch?v=<ID>
            if path == "/watch" or path.startswith("/watch/"):
                qs = parse_qs(parts.query)
                v = qs.get("v", [None])[0]
                if v and _YT_ID_RE.match(v):
                    video_id = v
            # /shorts/<ID>
            elif path.startswith("/shorts/"):
                seg = path[len("/shorts/") :].split("/")[0]
                if _YT_ID_RE.match(seg):
                    video_id = seg
            # /live/<ID>
            elif path.startswith("/live/"):
                seg = path[len("/live/") :].split("/")[0]
                if _YT_ID_RE.match(seg):
                    video_id = seg

        if video_id is None:
            return None
        return f"https://www.youtube.com/watch?v={video_id}"


youtube_handler = _YouTubeHandler()
register(youtube_handler)
