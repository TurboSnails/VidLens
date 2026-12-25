"""测试 sources/weixin_channels.py：视频号链接识别、同款比对与元数据解析（不联网）。"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import CancelToken, Platform, ResolvedLink, VideoMeta
from vidlens.sources.url import parse_input
from vidlens.sources.weixin_channels import (
    Candidate,
    ChannelsPost,
    WeixinChannelsSource,
    pick_match,
    search_keyword,
)

SHARE = "https://weixin.qq.com/sph/AbCdEf1234"
TITLE = "两个人5千元起步，自研工具做手工皮具，一年卖出700件"
DESC = f"{TITLE}@Someone618   #话题 #皮具"
AUTHOR = "某某的工作台"
T0 = 1793692800
DAY = 24 * 3600


# ── 链接识别 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    [
        SHARE,
        f"{SHARE}/",
        f"{SHARE}?from=share",
        f"看看这个视频 {SHARE}，不错",
        "https://channels.weixin.qq.com/finder-preview/pages/sph?id=AbCdEf1234",
    ],
)
def test_share_link_is_recognized(text: str) -> None:
    assert parse_input(text) == ResolvedLink(url=SHARE, platform=Platform.WEIXIN_CHANNELS)


@pytest.mark.parametrize(
    "url",
    [
        "https://weixin.qq.com/",
        "https://weixin.qq.com/sph/",
        "https://weixin.qq.com/sph/abc%2F..%2Fx",
        "https://weixin.qq.com/sph/AbCdEf1234/extra",
        "https://channels.weixin.qq.com/platform",
        "https://channels.weixin.qq.com/finder-preview/pages/sph",
        "https://channels.weixin.qq.com/finder-preview/pages/sph?id=a/b",
        "https://mp.weixin.qq.com/s/abcdef",
        "https://weixin.qq.com.evil.example/sph/AbCdEf1234",
        "https://evil-weixin.qq.com.example/sph/AbCdEf1234",
    ],
)
def test_other_links_are_rejected(url: str) -> None:
    with pytest.raises(VidLensError) as exc_info:
        parse_input(url)
    assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL


def test_official_account_link_does_not_block_a_later_video_link() -> None:
    result = parse_input("https://mp.weixin.qq.com/s/abc https://youtu.be/abc123XYZ00")
    assert result.platform == Platform.YOUTUBE


# ── 搜索词 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        (DESC, TITLE),
        ("#开头话题\n第二行才是标题 #话题\n正文", "第二行才是标题"),
        ("#只有 #话题", "只有 话题"),
        ("  ", ""),
        ("长" * 200, "长" * 60),
    ],
)
def test_search_keyword(description: str, expected: str) -> None:
    assert search_keyword(description) == expected


# ── 同款比对 ───────────────────────────────────────────────────────────


def _post(description: str = DESC, created_at: int | None = T0) -> ChannelsPost:
    return ChannelsPost(author=AUTHOR, description=description, created_at=created_at)


def _candidate(
    title: str = TITLE,
    author: str = AUTHOR,
    published_at: int | None = T0,
    url: str = "https://www.bilibili.com/video/BV1AAAAAAAAA",
) -> Candidate:
    return Candidate(url=url, title=title, author=author, published_at=published_at)


@pytest.mark.parametrize(
    "candidate",
    [
        _candidate(),
        _candidate(title="【两个人5千元起步】自研工具做手工皮具，一年卖出700件！"),
        _candidate(title="自研工具做手工皮具"),
        _candidate(published_at=T0 + 5 * DAY),
        _candidate(published_at=None),
    ],
)
def test_same_video_is_matched(candidate: Candidate) -> None:
    assert pick_match(_post(), [candidate]) == candidate


@pytest.mark.parametrize(
    "candidate",
    [
        pytest.param(_candidate(author="搬运工"), id="作者不同"),
        pytest.param(_candidate(author=f"{AUTHOR}粉丝"), id="作者名只是相近"),
        pytest.param(_candidate(title="今天聊聊怎么选咖啡豆"), id="标题无关"),
        pytest.param(_candidate(title=TITLE.replace("700", "900")), id="数字不同"),
        pytest.param(_candidate(published_at=T0 - 60 * DAY), id="发布时间相差太远"),
        pytest.param(_candidate(title="皮具"), id="标题太短"),
        pytest.param(_candidate(title="！！"), id="标题没有文字"),
    ],
)
def test_different_video_is_not_matched(candidate: Candidate) -> None:
    assert pick_match(_post(), [candidate]) is None


def test_closest_publish_date_wins_when_titles_tie() -> None:
    older = _candidate(published_at=T0 - 20 * DAY, url="https://www.bilibili.com/video/BV1older")
    newer = _candidate(published_at=T0 + DAY, url="https://www.bilibili.com/video/BV1newer")
    assert pick_match(_post(), [older, newer]) == newer


def test_better_title_wins_over_closer_date() -> None:
    exact = _candidate(published_at=T0 + 3 * DAY)
    similar = _candidate(title=TITLE.replace("手工皮具", "手工皮包"))
    assert pick_match(_post(), [similar, exact]) == exact


# ── 解析（假网络）──────────────────────────────────────────────────────


class FakeBilibili:
    def __init__(self) -> None:
        self.links: list[ResolvedLink] = []

    def resolve(self, link: ResolvedLink) -> VideoMeta:
        self.links.append(link)
        return VideoMeta(url=link.url, platform=link.platform, title=TITLE)

    def download(self, *args: Any) -> Any:
        raise AssertionError("不应调用")


def _feed(**feed: Any) -> dict[str, Any]:
    info = {"description": DESC, "createtime": T0, "picInfo": [], **feed}
    return {"data": {"authorInfo": {"nickname": AUTHOR}, "feedInfo": info}, "errCode": 0}


def _result(**item: Any) -> dict[str, Any]:
    base = {
        "bvid": "BV1bK411W797",
        "title": TITLE.replace("手工皮具", '<em class="keyword">手工皮具</em>'),
        "author": AUTHOR,
        "pubdate": T0,
    }
    return {"code": 0, "data": {"result": [{**base, **item}]}}


Reply = httpx.Response | Exception


def _run(
    feed: Any = None, search: Any = None
) -> tuple[Callable[[], VideoMeta], FakeBilibili, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    def reply(value: Any) -> httpx.Response:
        if isinstance(value, Exception):
            raise value
        return value if isinstance(value, httpx.Response) else httpx.Response(200, json=value)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.host == "channels.weixin.qq.com":
            return reply(_feed() if feed is None else feed)
        if request.url.host == "api.bilibili.com":
            return reply(_result() if search is None else search)
        assert str(request.url) == "https://www.bilibili.com/"
        return httpx.Response(200, headers={"Set-Cookie": "buvid3=x; Domain=.bilibili.com"})

    bilibili = FakeBilibili()
    source = WeixinChannelsSource(
        bilibili, lambda: httpx.Client(transport=httpx.MockTransport(handler))
    )
    link = ResolvedLink(url=SHARE, platform=Platform.WEIXIN_CHANNELS)
    return (lambda: source.resolve(link)), bilibili, requests


def test_resolve_hands_the_same_video_to_bilibili() -> None:
    resolve, bilibili, requests = _run()

    meta = resolve()

    assert meta.platform == Platform.BILIBILI
    assert bilibili.links == [
        ResolvedLink(url="https://www.bilibili.com/video/BV1bK411W797", platform=Platform.BILIBILI)
    ]
    assert json.loads(requests[0].content)["shortUri"] == "AbCdEf1234"
    assert requests[-1].url.params["keyword"] == TITLE
    assert "buvid3=x" in requests[-1].headers["Cookie"]


@pytest.mark.parametrize(
    "search",
    [
        _result(author="搬运工"),
        {"code": 0, "data": {"numResults": 0}},
        _result(bvid="../../evil"),
        {"code": 0, "data": {"result": [None, {"bvid": "BV1bK411W797"}]}},
    ],
)
def test_no_match_explains_what_to_do(search: Any) -> None:
    resolve, bilibili, _ = _run(search=search)

    with pytest.raises(VidLensError) as exc_info:
        resolve()

    assert exc_info.value.code == ErrorCode.NO_VIDEO
    for part in (AUTHOR, TITLE, "上传"):
        assert part in exc_info.value.message
    assert bilibili.links == []


def test_post_without_text_is_not_searched() -> None:
    resolve, _, requests = _run(feed=_feed(description=""))
    with pytest.raises(VidLensError) as exc_info:
        resolve()
    assert exc_info.value.code == ErrorCode.NO_VIDEO
    assert [r.url.host for r in requests] == ["channels.weixin.qq.com"]


@pytest.mark.parametrize(
    ("feed", "code"),
    [
        ({"errCode": -1, "errMsg": "permission verification failed"}, ErrorCode.DOWNLOAD_FAILED),
        (httpx.Response(500), ErrorCode.DOWNLOAD_FAILED),
        (httpx.Response(302, headers={"Location": "http://127.0.0.1/"}), ErrorCode.DOWNLOAD_FAILED),
        (httpx.Response(200, text="<html>"), ErrorCode.DOWNLOAD_FAILED),
        (httpx.Response(200, json=[]), ErrorCode.DOWNLOAD_FAILED),
        (httpx.ConnectTimeout("x"), ErrorCode.DOWNLOAD_FAILED),
        ({"data": {}, "errCode": 0}, ErrorCode.VIDEO_UNAVAILABLE),
        (_feed(picInfo=[{"url": "x"}]), ErrorCode.NO_VIDEO),
    ],
)
def test_weixin_failures(feed: Any, code: ErrorCode) -> None:
    resolve, _, requests = _run(feed=feed)
    with pytest.raises(VidLensError) as exc_info:
        resolve()
    assert exc_info.value.code == code
    assert len(requests) == 1


@pytest.mark.parametrize(
    "search",
    [
        {"code": 0, "data": {"v_voucher": "voucher_x"}},
        {"code": -412, "message": "request was banned"},
        httpx.Response(412),
        httpx.ReadTimeout("x"),
    ],
)
def test_bilibili_failure_is_not_reported_as_missing(search: Any) -> None:
    resolve, _, _ = _run(search=search)
    with pytest.raises(VidLensError) as exc_info:
        resolve()
    assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED
    assert "B 站" in exc_info.value.message


def test_weixin_itself_is_never_downloaded(tmp_path: Path) -> None:
    source = WeixinChannelsSource(FakeBilibili())
    meta = VideoMeta(url=SHARE, platform=Platform.WEIXIN_CHANNELS)
    with pytest.raises(VidLensError):
        source.download(meta, tmp_path, lambda _f, _m: None, CancelToken())
