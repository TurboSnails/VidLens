"""B 站平台处理器与链接规范化（不联网）。

导入即注册：
    import vidlens.sources.bilibili  # noqa: F401
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from vidlens.models import Platform
from vidlens.sources.base import register
from vidlens.sources.bilibili_ie import BilibiliShortIE

# 视频页所在主机（精确匹配）
_VIDEO_HOSTS: frozenset[str] = frozenset({"bilibili.com", "www.bilibili.com", "m.bilibili.com"})

# b23.tv 短链主机
_SHORT_HOST = "b23.tv"

# /video/BV<10 位字母数字> 或 /video/av<数字>，可带末尾 /
_VIDEO_PATH_RE = re.compile(r"^/video/(?:(?P<bv>[Bb][Vv][0-9A-Za-z]{10})|[Aa][Vv](?P<av>\d+))/?$")

# b23.tv 短链 code
_SHORT_CODE_RE = re.compile(r"^/(?P<code>[A-Za-z0-9]{4,16})/?$")

# 分 P 编号：1–9999 的整数
_PART_RE = re.compile(r"^[1-9]\d{0,3}$")


def canonical_video_url(url: str) -> str | None:
    """把 B 站单个视频页 URL 规范化为 https://www.bilibili.com/video/<BV 或 av 号>[?p=N]。

    只认 bilibili.com / www.bilibili.com / m.bilibili.com 的 /video/ 页面；
    p 为 1–9999 的整数时保留，其他查询参数丢弃。不是单个视频页时返回 None。
    """
    parts = urlsplit(url)
    if parts.scheme.lower() not in ("http", "https"):
        return None
    host = (parts.hostname or "").lower()
    if host not in _VIDEO_HOSTS:
        return None

    m = _VIDEO_PATH_RE.match(parts.path)
    if m is None:
        return None
    video_id = f"BV{m.group('bv')[2:]}" if m.group("bv") else f"av{m.group('av')}"

    canonical = f"https://www.bilibili.com/video/{video_id}"
    parts_p = parse_qs(parts.query, keep_blank_values=True).get("p", [])
    if parts_p and _PART_RE.match(parts_p[0]):
        canonical += f"?p={parts_p[0]}"
    return canonical


class _BilibiliHandler:
    """B 站平台处理器。"""

    def __init__(self) -> None:
        self.platform = Platform.BILIBILI
        self.domains: frozenset[str] = _VIDEO_HOSTS | {_SHORT_HOST}
        # 只加载内置 BiliBili 提取器（不含番剧、空间、直播等）
        self.extractor_names: list[str] = ["bilibili"]
        # b23.tv 短链由自定义提取器展开并校验
        self.extra_extractors: list[Any] = [BilibiliShortIE]

    def normalize(self, url: str) -> str | None:
        """规范化 B 站链接（不联网）；不是单个视频或合法短链时返回 None。"""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host == _SHORT_HOST:
            m = _SHORT_CODE_RE.match(parts.path)
            return f"https://b23.tv/{m.group('code')}" if m else None
        return canonical_video_url(url)


bilibili_handler = _BilibiliHandler()
register(bilibili_handler)
