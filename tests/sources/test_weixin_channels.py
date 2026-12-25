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
    _default_client,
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
        ("🎉🎉\n第二行才是标题", "第二行才是标题"),
        ("C#入门教程：十分钟上手", "C#入门教程：十分钟上手"),
        ("两个人和@张三一起做皮具", "两个人和 张三一起做皮具"),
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


def _picked(description: str, title: str, days: float, author: str = AUTHOR) -> bool:
    candidate = _candidate(title=title, author=author, published_at=T0 + int(days * DAY))
    return pick_match(_post(description), [candidate]) == candidate


@pytest.mark.parametrize(
    ("description", "title", "days"),
    [
        pytest.param(DESC, TITLE, 0, id="标题相同"),
        pytest.param(DESC, TITLE, 30, id="长标题相同，隔一段时间才发"),
        pytest.param(DESC, TITLE, -30, id="B 站先发"),
        pytest.param(DESC, f"【{TITLE.replace('，', '】', 1)}！", 0, id="只有标点不同"),
        pytest.param("ＡＩ Agent 做皮具", "ai agent做皮具", 3, id="大小写与全半角"),
        pytest.param("手工皮具的一天", "手工皮具的一天", 3, id="短标题相同且时间接近"),
        pytest.param("和@张三一起做手工皮具", "和张三一起做手工皮具", 0, id="@ 与正文连写"),
        pytest.param("怎么挑选一块好皮子", "怎么挑选一块好皮子？干货分享", 3, id="B 站多几个字"),
        pytest.param("怎么挑选一块好皮子，干货分享", "怎么挑选一块好皮子", 3, id="B 站少几个字"),
    ],
)
def test_same_video_is_matched(description: str, title: str, days: float) -> None:
    assert _picked(description, title, days)


@pytest.mark.parametrize(
    ("description", "title", "days"),
    [
        pytest.param(DESC, "今天聊聊怎么选咖啡豆", 0, id="标题无关"),
        pytest.param(DESC, TITLE, 30.1, id="长标题相同但时间太远"),
        pytest.param("手工皮具的一天", "手工皮具的一天", 3.1, id="短标题相同但时间不接近"),
        pytest.param("日常做皮具", "日常做皮具", 0, id="标题太短"),
        pytest.param("！！", "！！", 0, id="没有文字"),
        pytest.param("皮具创业第三期：开店选址", "皮具创业第二期：开店选址", 0, id="中文期数不同"),
        pytest.param("手工皮具创业真实经历（下）", "手工皮具创业真实经历（上）", 0, id="上下集"),
        pytest.param("手工皮具创业记第3期\n我们2个人", "手工皮具创业记第2期", 0, id="正文里的数字"),
        pytest.param("手工皮具创业记第3期 @小王2", "手工皮具创业记第2期", 0, id="提及里的数字"),
        pytest.param("手工皮具创业记 第3期", "手工皮具创业记", 0, id="B 站没写期数"),
        pytest.param("手工皮具创业记录", "手工皮具创业记录 Ⅱ", 0, id="罗马数字"),
        pytest.param("手工皮具创业记录", "手工皮具创业记录番外", 0, id="番外"),
        pytest.param("手工皮具3个月收入复盘", "手工皮具收入复盘", 0, id="中间少了数字"),
        pytest.param("广州手工皮具市场探店全记录", "杭州手工皮具市场探店全记录", 0, id="差一字"),
        pytest.param("开店翻车了\n上次聊过手工皮具怎么定价", "手工皮具怎么定价", 0, id="正文提到"),
        pytest.param("手工皮具日记本@小王开店啦", "手工皮具日记本：搬家", 0, id="标题被 @ 截断"),
        pytest.param("手工皮具的一天", "手工皮具的一天，和客户吵了起来", 0, id="多出太多"),
        pytest.param("怎么挑选一块好皮子", "怎么挑选一块好皮子干货分享", 3.1, id="时间不近"),
        pytest.param(f"{'长' * 60}之开店篇", f"{'长' * 60}之倒闭篇", 0, id="只有结尾不同"),
    ],
)
def test_different_video_is_not_matched(description: str, title: str, days: float) -> None:
    assert not _picked(description, title, days)


@pytest.mark.parametrize("author", ["搬运工", f"{AUTHOR}粉丝"])
def test_other_authors_are_not_matched(author: str) -> None:
    assert not _picked(DESC, TITLE, 0, author=author)


def test_missing_publish_time_is_not_matched() -> None:
    assert pick_match(_post(), [_candidate(published_at=None)]) is None
    assert pick_match(_post(created_at=None), [_candidate()]) is None


def test_repeated_title_needs_exactly_one_from_the_same_day() -> None:
    same_day = _candidate(published_at=T0 + DAY)
    later = _candidate(published_at=T0 + 2 * DAY, url="https://www.bilibili.com/video/BV1later")
    earlier = _candidate(published_at=T0 - 2 * DAY, url="https://www.bilibili.com/video/BV1early")
    another = _candidate(published_at=T0, url="https://www.bilibili.com/video/BV1again")

    assert pick_match(_post(), [later, same_day, earlier]) == same_day
    assert pick_match(_post(), [later, earlier]) is None
    assert pick_match(_post(), [same_day, another]) is None


def test_identical_title_beats_a_longer_one() -> None:
    exact = _candidate(title="怎么挑选一块好皮子", published_at=T0 + DAY)
    longer = _candidate(title="怎么挑选一块好皮子干货分享")
    assert pick_match(_post("怎么挑选一块好皮子"), [longer, exact]) == exact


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
        _result(bvid="BV1bK411W797?p=2"),
        _result(bvid="av123"),
        {"code": 0, "data": {"result": [None, {"bvid": "BV1bK411W797"}]}},
    ],
)
def test_no_match_explains_what_to_do(search: Any) -> None:
    resolve, bilibili, _ = _run(search=search)

    with pytest.raises(VidLensError) as exc_info:
        resolve()

    assert exc_info.value.code == ErrorCode.NO_VIDEO
    # 日志只写说明的首行，标题与作者不能出现在那里
    first, _, rest = exc_info.value.message.partition("\n")
    assert "上传" in first
    for part in (AUTHOR, TITLE):
        assert part not in first
        assert part in rest
    assert bilibili.links == []


def test_post_without_text_is_not_searched() -> None:
    resolve, _, requests = _run(feed=_feed(description=""))
    with pytest.raises(VidLensError) as exc_info:
        resolve()
    assert exc_info.value.code == ErrorCode.NO_VIDEO
    assert "没有标题" in exc_info.value.message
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
        ({"data": {}, "errCode": 0}, ErrorCode.DOWNLOAD_FAILED),
        ({"data": {}, "errCode": -1, "errMsg": "freq limit"}, ErrorCode.DOWNLOAD_FAILED),
        (
            {"data": {"errMsg": {"type": 2, "title": "此内容暂时无法播放"}}, "errCode": 0},
            ErrorCode.VIDEO_UNAVAILABLE,
        ),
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
        {"code": 0, "data": {}},
        {"code": 0, "data": {"result": 5}},
        {"code": 0, "data": {"result": "x"}},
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


def test_search_result_markup_is_removed() -> None:
    title = '皮具&amp;木作：<em class="keyword">两个人</em>的手工工作室日常记录'
    resolve, bilibili, _ = _run(
        feed=_feed(description="皮具&木作：两个人的手工工作室日常记录"), search=_result(title=title)
    )
    resolve()
    assert len(bilibili.links) == 1


def test_default_client_does_not_follow_redirects() -> None:
    with _default_client() as client:
        assert client.follow_redirects is False


def test_weixin_itself_is_never_downloaded(tmp_path: Path) -> None:
    source = WeixinChannelsSource(FakeBilibili())
    meta = VideoMeta(url=SHARE, platform=Platform.WEIXIN_CHANNELS)
    with pytest.raises(VidLensError):
        source.download(meta, tmp_path, lambda _f, _m: None, CancelToken())
