"""B 站 b23.tv 短链提取器（BilibiliShortIE）。

跟随短链跳转，只在跳转结果是 B 站单个视频页时交给内置 BiliBili 提取器。
不读取跳转后页面的内容，不使用登录状态或 cookies。
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from vidlens.errors import ErrorCode, VidLensError
from vidlens.sources.douyin_ie import VidLensExtractorError

try:
    from yt_dlp.extractor.common import InfoExtractor as _InfoExtractor
except ImportError:  # pragma: no cover
    raise

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)


class BilibiliShortIE(_InfoExtractor):  # type: ignore[misc]
    """b23.tv 短链：展开 → 校验 → url_result(规范视频页, "BiliBili")。"""

    IE_NAME = "vidlens:bilibili-short"
    _VALID_URL = r"https?://b23\.tv/(?P<id>[A-Za-z0-9]{4,16})/?$"

    def _real_extract(self, url: str) -> dict[str, Any]:
        # 延迟导入，避免与 bilibili.py（导入本模块）循环导入
        from vidlens.sources.bilibili import canonical_video_url

        code = self._match_id(url)
        urlh = self._request_webpage(
            url, code, note="正在展开 B 站短链", headers={"User-Agent": _UA}
        )
        try:
            final_url: str = urlh.url
        finally:
            # 只需要跳转后的地址，不读取响应内容；立即释放连接
            urlh.close()

        if (urlsplit(final_url).hostname or "").lower() == "b23.tv":
            raise VidLensExtractorError(
                VidLensError(ErrorCode.VIDEO_UNAVAILABLE, "该 B 站短链接无效或已过期。")
            )

        canonical = canonical_video_url(final_url)
        if canonical is None:
            raise VidLensExtractorError(
                VidLensError(
                    ErrorCode.UNSUPPORTED_URL,
                    "该短链接没有指向 B 站的单个视频（番剧、直播、空间等暂不支持），"
                    "只支持单个视频的链接。",
                )
            )

        video_id = canonical.rsplit("/", 1)[1].split("?", 1)[0]
        result: dict[str, Any] = self.url_result(canonical, ie="BiliBili", video_id=video_id)
        return result
