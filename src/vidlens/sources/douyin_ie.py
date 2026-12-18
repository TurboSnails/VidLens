"""抖音分享页提取器（DouyinShareIE）及纯函数 parse_share_page。

通过 iesdouyin.com 手机分享页提取视频元数据，不依赖登录状态或 cookies。
"""

from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlsplit

from vidlens.errors import ErrorCode, VidLensError

try:
    from yt_dlp.extractor.common import InfoExtractor as _InfoExtractor
    from yt_dlp.utils import ExtractorError as _ExtractorError
except ImportError:  # pragma: no cover
    raise

# iPhone Safari User-Agent（抖音手机分享页需要）
_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) "
    "Version/17.0 Mobile/15E148 Safari/604.1"
)

# 允许的视频域名（及其子域）
_VIDEO_HOSTS: frozenset[str] = frozenset(
    {
        "snssdk.com",
        "douyinvod.com",
        "amemv.com",
        "douyin.com",
        "iesdouyin.com",
        "zjcdn.com",
    }
)

# 跳转目标允许的主机基域
_REDIRECT_HOSTS: frozenset[str] = frozenset({"douyin.com", "iesdouyin.com"})


class VidLensExtractorError(_ExtractorError):  # type: ignore[misc]
    """携带 VidLensError 的提取器异常。

    expected=True 通知 yt-dlp 这是已知的业务错误（不打印堆栈）；
    yt-dlp 将其包成 DownloadError，_map_ydl_error 从 exc_info[1] 中取回原始 VidLensError。
    """

    def __init__(self, error: VidLensError) -> None:
        super().__init__(str(error), expected=True)
        self.vidlens_error = error


def _is_valid_video_url(url: str) -> bool:
    """检查视频地址是否合规：HTTPS 且主机属于抖音视频域名。"""
    if not url.startswith("https://"):
        return False
    parts = urlsplit(url)
    host = parts.netloc.split(":")[0].lower()
    return any(host == base or host.endswith("." + base) for base in _VIDEO_HOSTS)


def parse_share_page(html: str, video_id: str) -> dict[str, Any]:
    """从抖音分享页 HTML 提取 yt-dlp info dict。

    纯函数，可离线单测。失败时抛 VidLensError（非 VidLensExtractorError），
    由调用方包装为 VidLensExtractorError。
    """
    # 找 window._ROUTER_DATA = {...}</script>
    m = re.search(r"window\._ROUTER_DATA\s*=\s*(\{.*?\})\s*</script>", html, re.DOTALL)
    if not m:
        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈。",
        )

    try:
        router_data: dict[str, Any] = json.loads(m.group(1))
    except (json.JSONDecodeError, ValueError) as exc:
        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈。",
        ) from exc

    # 定位 videoInfoRes
    try:
        loader_data: dict[str, Any] = router_data["loaderData"]
        # 实测：iesdouyin.com 的 loaderData 键为字面量 "video_(id)/page"
        # 其中 "(id)" 是路由模板参数名，而非实际作品编号
        page_key = "video_(id)/page"
        if page_key not in loader_data:
            page_key = "note_(id)/page"
        video_info_res: dict[str, Any] = loader_data[page_key]["videoInfoRes"]
        item_list: list[Any] = video_info_res.get("item_list") or []
        filter_list: list[Any] = video_info_res.get("filter_list") or []
    except (KeyError, TypeError) as exc:
        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈。",
        ) from exc

    # 作品不可见
    if not item_list:
        if filter_list:
            filter_item: dict[str, Any] = filter_list[0]
            notice = str(filter_item.get("notice") or "作品不可见")
            detail_msg = str(filter_item.get("detail_msg") or "")
            msg = f"该抖音作品无法观看：{notice}"
            if detail_msg:
                msg += f"（{detail_msg}）"
            raise VidLensError(ErrorCode.VIDEO_UNAVAILABLE, msg)
        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈。",
        )

    item: dict[str, Any] = item_list[0]

    # 图文作品：images 非空，或无 play_addr
    images = item.get("images")
    video_field: dict[str, Any] = item.get("video") or {}
    play_addr: dict[str, Any] = video_field.get("play_addr") or {}
    url_list: list[str] = play_addr.get("url_list") or []

    if images or not url_list:
        raise VidLensError(ErrorCode.NO_VIDEO, "该抖音作品是图文，暂只支持视频作品。")

    # 验证视频地址
    video_url: str | None = None
    for candidate in url_list:
        if isinstance(candidate, str) and _is_valid_video_url(candidate):
            video_url = candidate
            break

    if video_url is None:
        raise VidLensError(
            ErrorCode.DOWNLOAD_FAILED,
            "抖音页面结构可能已改版，暂时无法解析，请稍后重试或反馈。",
        )

    # 构造 info dict
    aweme_id = str(item.get("aweme_id") or video_id)
    desc = str(item.get("desc") or "").strip() or f"抖音作品 {aweme_id}"
    author: dict[str, Any] = item.get("author") or {}
    uploader_name = str(author.get("nickname") or "").strip() or None

    duration_ms = video_field.get("duration")
    duration_s: float | None = None
    if duration_ms is not None:
        with contextlib.suppress(TypeError, ValueError):
            duration_s = int(duration_ms) / 1000.0

    create_time = item.get("create_time")
    timestamp: int | None = None
    upload_date: str | None = None
    if create_time is not None:
        try:
            ts = int(create_time)
            timestamp = ts
            cst = timezone(timedelta(hours=8))
            dt = datetime.fromtimestamp(ts, tz=cst)
            upload_date = dt.strftime("%Y%m%d")
        except (TypeError, ValueError, OSError):
            pass

    cover: dict[str, Any] = video_field.get("cover") or {}
    cover_urls: list[str] = cover.get("url_list") or []
    thumbnail = cover_urls[0] if cover_urls else None

    webpage_url = f"https://www.douyin.com/video/{aweme_id}"

    return {
        "id": aweme_id,
        "title": desc,
        "uploader": uploader_name,
        "duration": duration_s,
        "timestamp": timestamp,
        "upload_date": upload_date,
        "thumbnail": thumbnail,
        "webpage_url": webpage_url,
        "formats": [
            {
                "url": video_url,
                "ext": "mp4",
                "format_id": "share",
                "vcodec": "h264",
                "acodec": "aac",
                "http_headers": {"User-Agent": _UA},
            }
        ],
    }


class DouyinShareIE(_InfoExtractor):  # type: ignore[misc]
    """抖音作品提取器（通过 iesdouyin.com 手机分享页）。

    支持 v.douyin.com 短链与 www.douyin.com/video/<id> 规范形式。
    """

    IE_NAME = "vidlens:douyin"
    # 短链：v.douyin.com/<code>/
    # 规范形式：www.douyin.com/video/<id> 或 /note/<id>
    _VALID_URL = (
        r"https://(?:"
        r"v\.douyin\.com/(?P<code>[A-Za-z0-9_-]{4,32})/?|"
        r"www\.douyin\.com/(?:video|note)/(?P<id>\d+)"
        r")"
    )

    def _real_extract(self, url: str) -> dict[str, Any]:
        m = self._match_valid_url(url)
        code: str | None = m.group("code")
        video_id_direct: str | None = m.group("id")

        if code is not None:
            # 短链：跟随跳转，校验目标 URL，提取作品 ID
            video_id = self._follow_short_link(url, code)
        else:
            assert video_id_direct is not None
            video_id = video_id_direct

        # 获取 iesdouyin 分享页
        share_url = f"https://www.iesdouyin.com/share/video/{video_id}/"
        html: str = self._download_webpage(
            share_url,
            video_id,
            note="正在获取抖音分享页",
            headers={"User-Agent": _UA},
        )

        try:
            return parse_share_page(html, video_id)
        except VidLensError as exc:
            raise VidLensExtractorError(exc) from exc

    def _follow_short_link(self, url: str, code: str) -> str:
        """跟随 v.douyin.com 短链，校验目标，返回作品 ID。"""
        urlh = self._request_webpage(
            url,
            code,
            note="正在跟随抖音短链",
            headers={"User-Agent": _UA},
        )
        try:
            final_url: str = urlh.url
        finally:
            # 只需要跳转后的地址，不读取响应内容；立即释放连接
            urlh.close()

        # 校验最终主机
        parts = urlsplit(final_url)
        host = parts.netloc.split(":")[0].lower()
        host_ok = any(host == base or host.endswith("." + base) for base in _REDIRECT_HOSTS)
        if not host_ok:
            raise VidLensExtractorError(
                VidLensError(ErrorCode.UNSUPPORTED_URL, "该短链接没有指向抖音作品。")
            )

        # 路径必须匹配 /share/(video|note)/<id> 或 /(video|note)/<id>
        path = parts.path.rstrip("/")
        pm = re.match(r"^/(?:share/)?(?:video|note)/(\d+)$", path)
        if not pm:
            raise VidLensExtractorError(
                VidLensError(ErrorCode.UNSUPPORTED_URL, "该短链接没有指向抖音作品。")
            )

        return pm.group(1)
