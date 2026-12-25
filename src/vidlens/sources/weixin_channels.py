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

# 搜索词长度上限；标题过长时 B 站搜索反而搜不到。只用于搜索，不用于比对
_MAX_KEYWORD = 60

# 比对规则。同一作者常发标题相近的系列视频，因此只认标题完全相同：
# 只差几个字的标题（广州 / 杭州、上 / 下、多个副标题）往往是不同的视频
_MIN_TITLE = 6  # 标题至少要有的字数
_DAY_S = 24 * 3600
_MAX_GAP_S = 3 * _DAY_S  # 两边发布时间最多相差多久
_REPEATED_GAP_S = _DAY_S  # 作者有多条同标题视频时，最多相差多久

# 紧跟在英文或数字后的 # 不是话题（如 C#）
_HASH = r"(?<![A-Za-z0-9])[#＃]"
_HASHTAG_RE = re.compile(_HASH + r"[^\s#＃]+")
_MENTION_RE = re.compile(r"[@＠][^\s@＠#＃]+")
_SYMBOL_RE = re.compile(_HASH + r"|[@＠]")
# 期数字样；写在标签或正文里、标题却没有时，说明标题不足以区分是哪一条
_NUMBER = "[0-9零一二三四五六七八九十百]+"
_EPISODE_RE = re.compile(
    # 天、部、节、篇等单位前有「第」才算，避免误认「用了3天」
    rf"第{_NUMBER}[期集话回季章弹课讲节天部篇]|{_NUMBER}[期集话回季章弹课讲]"
    r"|[上中下][集篇部]|\([上中下终]\)|终章|大结局|(?:ep|vol|part|day)[. ]?[0-9]+"
)
_BVID_RE = re.compile(r"BV[0-9A-Za-z]{10}")
_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class ChannelsPost:
    """视频号分享页上能看到的信息。"""

    author: str
    description: str
    created_at: int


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


def _fold(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def _normalize(text: str) -> str:
    """忽略大小写、全半角、空白与标点差异；会改变含义的符号保留（1.5、1-2、C++、C#）。"""
    folded = _fold(text)
    kept: list[str] = []
    for i, ch in enumerate(folded):
        before, after = folded[i - 1 : i], folded[i + 1 : i + 2]
        between_digits = before.isdigit() and after.isdigit()
        after_latin = before.isascii() and (before.isalpha() or before == "+")
        if ch.isalnum() or (ch in ".-" and between_digits) or (ch in "+#" and after_latin):
            kept.append(ch)
    return "".join(kept)


def _episodes(text: str) -> set[str]:
    return set(_EPISODE_RE.findall(_fold(text)))


def _strip_tags(line: str) -> str:
    """去掉 @ 提及与话题标签，折叠空白。"""
    return " ".join(_HASHTAG_RE.sub(" ", _MENTION_RE.sub(" ", line)).split())


def _drop_symbols(line: str) -> str:
    """只去掉话题和提及的符号，保留后面的文字。"""
    return " ".join(_SYMBOL_RE.sub(" ", line).split())


def _title_line(description: str) -> str:
    """文案中充当标题的一行：首个去掉标签后仍有文字的行；都没有时取首个有文字的行。"""
    lines = [line for line in description.splitlines() if _normalize(line)]
    return next((x for x in lines if _normalize(_strip_tags(x))), lines[0] if lines else "")


def search_keyword(description: str) -> str:
    """从视频号文案取出搜索词；没有文字时为空。"""
    line = _title_line(description)
    keyword = _strip_tags(line)
    if len(_normalize(keyword)) < _MIN_TITLE:
        # @ 或 # 与正文连写时，去掉标签会连正文一起去掉
        keyword = _drop_symbols(line)
    return keyword[:_MAX_KEYWORD]


def _same_title(title: str, description: str) -> bool:
    """B 站标题与文案的标题行是否相同（文案可以多出标签、提及和后续正文）。"""
    normalized = _normalize(title)
    if len(normalized) < _MIN_TITLE:
        return False
    line = _title_line(description)
    if normalized not in (_normalize(_strip_tags(line)), _normalize(_drop_symbols(line))):
        return False
    return _episodes(description) <= _episodes(title)


def pick_match(post: ChannelsPost, candidates: list[Candidate]) -> Candidate | None:
    """选出与视频号是同一条的视频：作者同名、标题相同、发布时间接近。

    没有把握时返回 None，不猜。
    """
    author = _normalize(post.author)
    if not author:
        return None
    # 按链接去重；先数同标题的有几条，再看发布时间
    same = {
        item.url: item
        for item in candidates
        if _normalize(item.author) == author and _same_title(item.title, post.description)
    }
    limit = _MAX_GAP_S if len(same) == 1 else _REPEATED_GAP_S
    close = [
        item
        for item in same.values()
        if item.published_at is not None and abs(item.published_at - post.created_at) <= limit
    ]
    return close[0] if len(close) == 1 else None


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
    payload = _json_object(resp, changed)
    data = payload.get("data")
    if payload.get("errCode") != 0 or not isinstance(data, dict):
        raise changed
    author_info, feed = data.get("authorInfo"), data.get("feedInfo")
    author = author_info.get("nickname") if isinstance(author_info, dict) else None
    if feed is None and isinstance(data.get("errMsg"), dict):
        # 链接无效或作品不可见时，只返回 errMsg（如「此内容暂时无法播放」）
        raise VidLensError(
            ErrorCode.VIDEO_UNAVAILABLE, "该视频号链接无效、已过期，或视频已被删除。"
        )
    if not isinstance(feed, dict) or not isinstance(author, str) or not author.strip():
        raise changed
    description, created_at = feed.get("description"), _int_or_none(feed.get("createtime"))
    if feed.get("picInfo"):
        raise VidLensError(ErrorCode.NO_VIDEO, "该视频号作品是图文，暂只支持视频作品。")
    if not isinstance(description, str) or created_at is None:
        raise changed
    return ChannelsPost(author=author.strip(), description=description, created_at=created_at)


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

    results = data.get("result")
    if results is None and data.get("numResults") == 0:
        return []
    if not isinstance(results, list):
        raise failed

    candidates: list[Candidate] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        bvid, title, author = item.get("bvid"), item.get("title"), item.get("author")
        if not (isinstance(bvid, str) and isinstance(title, str) and isinstance(author, str)):
            continue
        if not _BVID_RE.fullmatch(bvid):
            continue
        candidates.append(
            Candidate(
                url=f"https://www.bilibili.com/video/{bvid}",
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
            if not keyword:
                raise VidLensError(
                    ErrorCode.NO_VIDEO,
                    "这条视频号没有标题，无法查找同款视频。可以把视频文件或录屏拖到上传区域来分析。",
                )
            match = pick_match(post, search_bilibili(client, keyword))
        if match is None:
            # 日志只写首行：标题与作者放在后面几行，不进日志
            raise VidLensError(
                ErrorCode.NO_VIDEO,
                "视频号的视频只能在微信里看，也没有在 B 站找到同一条。"
                "可以把视频文件或录屏拖到上传区域来分析。\n"
                f"作者：{post.author}\n标题：{keyword}",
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
