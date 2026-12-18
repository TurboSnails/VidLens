"""X（Twitter）平台处理器。"""

import re
from urllib.parse import urlsplit

from vidlens.models import Platform
from vidlens.sources.base import register

# X status URL: /<user>/status/<numeric_id>
_X_STATUS_RE = re.compile(r"^/([A-Za-z0-9_]{1,50})/status/(\d+)/?$")


class _XHandler:
    def __init__(self) -> None:
        self.platform = Platform.X
        self.domains: frozenset[str] = frozenset(
            {
                "x.com",
                "www.x.com",
                "twitter.com",
                "www.twitter.com",
                "mobile.twitter.com",
            }
        )
        self.extractor_names: list[str] = [
            "twitter",
            "TwitterBroadcast",
            "TwitterShortenerIE",
        ]

    def normalize(self, url: str) -> str | None:
        """规范化为 https://x.com/<user>/status/<id>。

        非 status 链接（如 /home、/user 等）返回 None。
        """
        parts = urlsplit(url)
        host = parts.netloc.lower().split(":")[0]
        if host not in self.domains:
            return None

        m = _X_STATUS_RE.match(parts.path)
        if not m:
            return None

        user, status_id = m.group(1), m.group(2)
        return f"https://x.com/{user}/status/{status_id}"


x_handler = _XHandler()
register(x_handler)
