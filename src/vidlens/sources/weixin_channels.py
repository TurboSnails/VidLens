"""微信视频号：读出标题与作者，改用 B 站上同作者的同款视频。

视频号的网页只给标题、作者和封面，视频只能在微信里播放，因此不下载视频号本身：
1. WeixinChannelsHandler 识别分享链接（不联网）；
2. WeixinChannelsSource.resolve 读取标题与作者，在 B 站搜索，核对后返回 B 站视频的元数据；
   之后的下载按 meta.platform（B 站）进行，与普通 B 站任务相同。

不使用微信登录状态或 cookies。对不上时宁可报「没找到」，也不分析别的视频。
"""

from __future__ import annotations

import html
import re
import secrets
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import (
    CancelToken,
    DownloadedMedia,
    Platform,
    ProgressCallback,
    ResolvedLink,
    VideoMeta,
)
from vidlens.sources.base import register
from vidlens.sources.bilibili import canonical_video_url
from vidlens.stages import VideoSource

_SHARE_HOST = "weixin.qq.com"
_PAGE_HOST = "channels.weixin.qq.com"
_PAGE_PATH = "/finder-preview/pages/sph"
_ID = r"[A-Za-z0-9_-]{6,32}"
_ID_RE = re.compile(_ID)
_SHARE_PATH_RE = re.compile(rf"/sph/(?P<id>{_ID})/?")

_FEED_API = f"https://{_PAGE_HOST}/finder-preview/api/feed/get_feed_info"
_BILIBILI_HOME = "https://www.bilibili.com/"
_BILIBILI_SEARCH = "https://api.bilibili.com/x/web-interface/search/type"

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
)
_TIMEOUT_S = 15.0

# 搜索词长度上限；标题过长时 B 站搜索反而搜不到
_MAX_KEYWORD = 60
# 两边发布时间最多相差的天数：同作者的系列视频标题相近，靠它排除旧的一期
_MAX_DATE_GAP_S = 30 * 24 * 3600
# 一方完整包含另一方时，较短一方至少要有的字数
_MIN_CONTAINED = 6
_MIN_SIMILARITY = 0.8

_HASHTAG_RE = re.compile(r"[#＃][^\s#＃]+")
_MENTION_RE = re.compile(r"[@＠][^\s@＠#＃]+")
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class ChannelsPost:
    """视频号分享页上能看到的信息。"""

    author: str
    description: str
    created_at: int | None


@dataclass(frozen=True)
class Candidate:
    """B 站搜索结果中的一条视频。"""

    url: str
    title: str
    author: str
    published_at: int | None


class WeixinChannelsHandler:
    """视频号平台处理器：只认单个视频的分享链接。"""

    def __init__(self) -> None:
        self.platform = Platform.WEIXIN_CHANNELS
        self.domains: frozenset[str] = frozenset({_SHARE_HOST, _PAGE_HOST})
        # 视频号链接不交给下载器
        self.extractor_names: list[str] = []
        self.extra_extractors: list[Any] = []

    def normalize(self, url: str) -> str | None:
        """规范化为 https://weixin.qq.com/sph/<编号>；不是单个视频的分享链接时返回 None。"""
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        video_id: str | None = None
        if host == _SHARE_HOST:
            m = _SHARE_PATH_RE.fullmatch(parts.path)
            video_id = m.group("id") if m else None
        elif host == _PAGE_HOST and parts.path.rstrip("/") == _PAGE_PATH:
            ids = parse_qs(parts.query).get("id", [])
            video_id = ids[0] if ids and _ID_RE.fullmatch(ids[0]) else None
        return f"https://{_SHARE_HOST}/sph/{video_id}" if video_id else None


weixin_channels_handler = WeixinChannelsHandler()
register(weixin_channels_handler)


# ── 比对（纯函数）─────────────────────────────────────────────────────


def _clean(text: str) -> str:
    """去掉话题标签与 @ 提及，折叠空白。"""
    return " ".join(_MENTION_RE.sub(" ", _HASHTAG_RE.sub(" ", text)).split())


def search_keyword(description: str) -> str:
    """从视频号文案取出搜索词：首个有正文的行；只有话题标签时用标签文字。"""
    for line in description.splitlines():
        cleaned = _clean(line)
        if cleaned:
            return cleaned[:_MAX_KEYWORD]
    return " ".join(re.sub(r"[#＃@＠]", " ", description).split())[:_MAX_KEYWORD]


def _normalize(text: str) -> str:
    """只留文字与数字，忽略大小写、全半角与标点差异。"""
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(ch for ch in folded if ch.isalnum())


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+", unicodedata.normalize("NFKC", text)))


def _similarity(title: str, description: str) -> float:
    """标题与文案的相似度（0–1）。文案常比标题长，因此也与等长的开头比较。"""
    a = _normalize(title)
    if not a:
        return 0.0
    best = 0.0
    for text in (search_keyword(description), _clean(description)):
        b = _normalize(text)
        if not b:
            continue
        shorter, longer = sorted((a, b), key=len)
        if a == b or (len(shorter) >= _MIN_CONTAINED and shorter in longer):
            return 1.0
        for other in (b, b[: len(a)]):
            best = max(best, SequenceMatcher(None, a, other, autojunk=False).ratio())
    return best


def pick_match(post: ChannelsPost, candidates: list[Candidate]) -> Candidate | None:
    """选出与视频号是同一条的视频：作者同名、标题相近、发布时间接近；没有把握时返回 None。"""
    author = _normalize(post.author)
    if not author:
        return None
    scored: list[tuple[float, float, Candidate]] = []
    for item in candidates:
        if _normalize(item.author) != author:
            continue
        # 标题里的数字文案中没有：多半是同系列的另一期
        if not _numbers(item.title) <= _numbers(post.description):
            continue
        if post.created_at is None or item.published_at is None:
            gap = float(_MAX_DATE_GAP_S)
        else:
            gap = float(abs(item.published_at - post.created_at))
            if gap > _MAX_DATE_GAP_S:
                continue
        score = _similarity(item.title, post.description)
        if score >= _MIN_SIMILARITY:
            scored.append((-score, gap, item))
    return min(scored, key=lambda s: s[:2])[2] if scored else None


# ── 网络 ──────────────────────────────────────────────────────────────


def _default_client() -> httpx.Client:
    # 不跟随跳转：只访问上面写死的地址
    return httpx.Client(timeout=_TIMEOUT_S, headers={"User-Agent": _UA}, follow_redirects=False)


def _int_or_none(value: Any) -> int | None:
    return value if isinstance(value, int) and value > 0 else None


def _json_object(resp: httpx.Response, error: VidLensError) -> dict[str, Any]:
    try:
        payload = resp.json()
    except ValueError as exc:
        raise error from exc
    if not isinstance(payload, dict):
        raise error
    return payload


def fetch_post(client: httpx.Client, share_url: str) -> ChannelsPost:
    """读取视频号分享页展示的标题与作者（与该网页自身发出的请求一致）。"""
    video_id = share_url.rsplit("/", 1)[1]
    page = f"https://{_PAGE_HOST}{_PAGE_PATH}"
    changed = VidLensError(
        ErrorCode.DOWNLOAD_FAILED,
        "读取视频号信息失败，可能是微信改了页面，请稍后重试；也可以上传视频文件来分析。",
    )
    try:
        resp = client.post(
            _FEED_API,
            params={"_rid": f"{int(time.time()):x}-{secrets.token_hex(4)}", "_pageUrl": page},
            headers={"Origin": f"https://{_PAGE_HOST}", "Referer": f"{page}?id={video_id}"},
            json={"baseReq": {"generalToken": ""}, "shortUri": video_id},
        )
    except httpx.HTTPError as exc:
        raise VidLensError(ErrorCode.DOWNLOAD_FAILED, "连接微信失败，请检查网络后重试。") from exc
    if not resp.is_success:
        raise changed
    data = _json_object(resp, changed).get("data")
    if not isinstance(data, dict):
        raise changed
    author_info, feed = data.get("authorInfo"), data.get("feedInfo")
    author = author_info.get("nickname") if isinstance(author_info, dict) else None
    if not isinstance(feed, dict) or not isinstance(author, str) or not author.strip():
        raise VidLensError(
            ErrorCode.VIDEO_UNAVAILABLE, "该视频号链接无效、已过期，或视频已被删除。"
        )
    if feed.get("picInfo"):
        raise VidLensError(ErrorCode.NO_VIDEO, "该视频号作品是图文，暂只支持视频作品。")
    description = feed.get("description")
    return ChannelsPost(
        author=author.strip(),
        description=description if isinstance(description, str) else "",
        created_at=_int_or_none(feed.get("createtime")),
    )


def search_bilibili(client: httpx.Client, keyword: str) -> list[Candidate]:
    """在 B 站搜索视频。"""
    failed = VidLensError(
        ErrorCode.DOWNLOAD_FAILED, "在 B 站查找同款视频失败，可能是请求太频繁，请过几分钟再重试。"
    )
    try:
        # 搜索接口需要首页下发的匿名标识
        client.get(_BILIBILI_HOME)
        resp = client.get(
            _BILIBILI_SEARCH,
            params={"search_type": "video", "keyword": keyword},
            headers={"Referer": "https://search.bilibili.com/"},
        )
    except httpx.HTTPError as exc:
        raise VidLensError(ErrorCode.DOWNLOAD_FAILED, "连接 B 站失败，请检查网络后重试。") from exc
    if not resp.is_success:
        raise failed
    payload = _json_object(resp, failed)
    data = payload.get("data")
    # 被风控时 code 仍为 0，但只返回 v_voucher；不能当成「没搜到」
    if payload.get("code") != 0 or not isinstance(data, dict) or "v_voucher" in data:
        raise failed

    candidates: list[Candidate] = []
    for item in data.get("result") or []:
        if not isinstance(item, dict):
            continue
        url = canonical_video_url(f"https://www.bilibili.com/video/{item.get('bvid')}")
        title, author = item.get("title"), item.get("author")
        if url is None or not isinstance(title, str) or not isinstance(author, str):
            continue
        candidates.append(
            Candidate(
                url=url,
                title=html.unescape(_TAG_RE.sub("", title)),
                author=html.unescape(author),
                published_at=_int_or_none(item.get("pubdate")),
            )
        )
    return candidates


class WeixinChannelsSource:
    """视频号来源：找到 B 站同款后，交给 B 站来源处理。"""

    def __init__(
        self,
        bilibili: VideoSource,
        client_factory: Callable[[], httpx.Client] = _default_client,
    ) -> None:
        self._bilibili = bilibili
        self._client_factory = client_factory

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        with self._client_factory() as client:
            post = fetch_post(client, link.url)
            keyword = search_keyword(post.description)
            match = pick_match(post, search_bilibili(client, keyword)) if keyword else None
        if match is None:
            raise VidLensError(
                ErrorCode.NO_VIDEO,
                f"视频号的视频只能在微信里看，也没有在 B 站找到同一条"
                f"（作者：{post.author}；标题：{keyword or '无'}）。"
                "可以把视频文件或录屏拖到上传区域来分析。",
            )
        return self._bilibili.resolve(ResolvedLink(url=match.url, platform=Platform.BILIBILI))

    def download(
        self,
        meta: VideoMeta,
        dest_dir: Path,
        progress: ProgressCallback,
        cancel: CancelToken,
    ) -> DownloadedMedia:
        # resolve 返回的是 B 站元数据，下载不会走到这里
        raise VidLensError(ErrorCode.UNSUPPORTED_URL, "视频号视频无法直接下载。")
