"""抖音平台处理器。

导入即注册：
    import vidlens.sources.douyin  # noqa: F401
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

from vidlens.models import Platform
from vidlens.sources.base import register
from vidlens.sources.douyin_ie import DouyinShareIE

# 短链 code 格式：4–32 位字母数字及 - _
_SHORT_CODE_RE = re.compile(r"^[A-Za-z0-9_-]{4,32}$")

# 有效视频/笔记 ID：纯数字
_VIDEO_ID_RE = re.compile(r"^\d+$")


class _DouyinHandler:
    """抖音平台处理器。"""

    def __init__(self) -> None:
        self.platform = Platform.DOUYIN
        self.domains: frozenset[str] = frozenset(
            {
                "douyin.com",
                "www.douyin.com",
                "m.douyin.com",
                "v.douyin.com",
                "iesdouyin.com",
                "www.iesdouyin.com",
            }
        )
        # 不使用内置提取器，改用 extra_extractors 手动注册 DouyinShareIE
        self.extractor_names: list[str] = []
        # 需要在 YoutubeDL 实例上手动注册的提取器类
        self.extra_extractors: list[Any] = [DouyinShareIE]

    def normalize(self, url: str) -> str | None:
        """把抖音 URL 规范化为标准形式（不联网）。

        返回规范化 URL 或 None（不是单个作品链接）。
        """
        parts = urlsplit(url)
        host = parts.netloc.split(":")[0].lower()
        if host not in self.domains:
            return None

        path = parts.path.rstrip("/")
        query = parse_qs(parts.query)

        # --- v.douyin.com/<code> 短链 ---
        if host == "v.douyin.com":
            code = path.lstrip("/").split("/")[0]
            if _SHORT_CODE_RE.match(code):
                return f"https://v.douyin.com/{code}/"
            return None

        # --- iesdouyin.com/share/(video|note)/<id> ---
        if host in ("iesdouyin.com", "www.iesdouyin.com"):
            m = re.match(r"^/share/(?:video|note)/(\d+)", path)
            if m:
                return f"https://www.douyin.com/video/{m.group(1)}"
            return None

        # --- douyin.com 子域（www、m 等） ---
        # /video/<id> 或 /note/<id>
        m2 = re.match(r"^/(?:video|note)/(\d+)", path)
        if m2:
            return f"https://www.douyin.com/video/{m2.group(1)}"

        # 带 modal_id=<数字id> 的查询参数
        modal_ids = query.get("modal_id", [])
        if modal_ids and _VIDEO_ID_RE.match(modal_ids[0]):
            return f"https://www.douyin.com/video/{modal_ids[0]}"

        # 其他路径（/user/、/search/、根路径等）→ 不支持
        return None


douyin_handler = _DouyinHandler()
register(douyin_handler)
