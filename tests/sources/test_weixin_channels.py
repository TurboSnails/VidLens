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


def _post(description: str = DESC) -> ChannelsPost:
    return ChannelsPost(author=AUTHOR, description=description, created_at=T0)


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
        pytest.param(DESC, TITLE, 3, id="晚三天"),
        pytest.param(DESC, TITLE, -3, id="早三天"),
        pytest.param(DESC, f"【{TITLE.replace('，', '】', 1)}！", 0, id="只有标点不同"),
        pytest.param("ＡＩ Agent 做皮具", "ai agent做皮具", 0, id="大小写与全半角"),
        pytest.param("和@张三一起做手工皮具", "和张三一起做手工皮具", 0, id="@ 与正文连写"),
        pytest.param("皮具-日记...与故事", "皮具日记与故事", 0, id="普通横线与省略号"),
        pytest.param("日常做皮具啊", "日常做皮具啊", 0, id="六个字"),
        pytest.param("皮具日记第三期 #手工", "皮具日记第三期", 0, id="两边都写了期数"),
        pytest.param("卖出10,000件皮具", "卖出10000件皮具", 0, id="千分位"),
        pytest.param("做皮具的日常@Some618#创业", "做皮具的日常", 0, id="提及后紧跟标签"),
        pytest.param("C#入门教程十分钟上手", "C#入门教程，十分钟上手", 0, id="C#"),
    ],
)
def test_same_video_is_matched(description: str, title: str, days: float) -> None:
    assert _picked(description, title, days)


@pytest.mark.parametrize(
    ("description", "title", "days"),
    [
        pytest.param(DESC, "今天聊聊怎么选咖啡豆", 0, id="标题无关"),
        pytest.param(DESC, TITLE, 3.1, id="时间不接近"),
        pytest.param("日常做皮具", "日常做皮具", 0, id="五个字"),
        pytest.param("！！", "！！", 0, id="没有文字"),
        pytest.param("皮具创业第三期：开店选址", "皮具创业第二期：开店选址", 0, id="期数不同"),
        pytest.param("皮具创业真实经历（下）", "皮具创业真实经历（上）", 0, id="上下集"),
        pytest.param("广州皮具市场探店", "杭州皮具市场探店", 0, id="差一字"),
        pytest.param("皮具创业记录", "皮具创业记录：搬家", 0, id="B 站多出副标题"),
        pytest.param("皮具创业记录：开店", "皮具创业记录", 0, id="B 站少了副标题"),
        pytest.param("皮具创业记录 #第三期", "皮具创业记录", 0, id="期数在标签里"),
        pytest.param("皮具创业记录\n第3集 开店", "皮具创业记录", 0, id="期数在正文里"),
        pytest.param("皮具创业记录 #下集", "皮具创业记录", 0, id="下集在标签里"),
        pytest.param("皮具创业记录\n（下）", "皮具创业记录", 0, id="括号里的下"),
        pytest.param("皮具创业记录 #EP3", "皮具创业记录", 0, id="英文期数"),
        pytest.param("开店翻车了\n上次聊过皮具怎么定价", "皮具怎么定价", 0, id="正文提到"),
        pytest.param("月入1.5万的皮具店", "月入15万的皮具店", 0, id="小数点"),
        pytest.param("皮具教程1-2合辑", "皮具教程12合辑", 0, id="数字范围"),
        pytest.param("C++入门教程十分钟", "C入门教程十分钟", 0, id="C++"),
        pytest.param("C#入门教程十分钟", "C入门教程十分钟", 0, id="C#"),
        pytest.param(f"{'长' * 60}之开店篇", f"{'长' * 60}之倒闭篇", 0, id="只有结尾不同"),
    ],
)
def test_different_video_is_not_matched(description: str, title: str, days: float) -> None:
    assert not _picked(description, title, days)


@pytest.mark.parametrize(
    "episode",
    [
        *(f"第三{unit}" for unit in "期集话回季章弹课讲节天部篇"),
        *(f"3{unit}" for unit in "期集话回季章弹课讲"),
        *("上集", "中篇", "下部", "（终）", "终章", "大结局", "EP3", "Vol.3", "part 3", "Day3"),
    ],
)
def test_episode_missing_from_the_title_is_not_matched(episode: str) -> None:
    assert not _picked(f"皮具创业记录\n{episode}", "皮具创业记录", 0)


def test_plain_numbers_in_the_text_do_not_prevent_a_match() -> None:
    assert _picked("皮具创业记录\n用了3天，做了2部分", "皮具创业记录", 0)


@pytest.mark.parametrize("author", ["搬运工", f"{AUTHOR}粉丝"])
def test_other_authors_are_not_matched(author: str) -> None:
    assert not _picked(DESC, TITLE, 0, author=author)


def _dated(name: str, days: float | None) -> Candidate:
    published_at = None if days is None else T0 + int(days * DAY)
    return _candidate(published_at=published_at, url=f"https://www.bilibili.com/video/{name}")


def test_missing_publish_time_is_not_matched() -> None:
    assert pick_match(_post(), [_dated("a", None)]) is None


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        ([2, 1, -2], 1),
        ([1.1, 30], None),
        ([2, -5], None),
        ([2, None], None),
        ([0, 1], None),
    ],
)
def test_repeated_title_needs_exactly_one_within_a_day(
    days: list[float | None], expected: int | None
) -> None:
    candidates = [_dated(str(i), d) for i, d in enumerate(days)]
    match = pick_match(_post(), candidates)
    assert match == (None if expected is None else candidates[expected])


def test_duplicate_results_count_once() -> None:
    assert pick_match(_post(), [_dated("a", 2), _dated("a", 2)]) == _dated("a", 2)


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
        (_feed(createtime="x"), ErrorCode.DOWNLOAD_FAILED),
        (_feed(description=None), ErrorCode.DOWNLOAD_FAILED),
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
