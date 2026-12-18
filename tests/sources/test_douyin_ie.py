"""测试 DouyinShareIE 与 parse_share_page。

覆盖 video-acquisition 规范所有 6 个场景，以及 DouyinShareIE 的网络部分（monkeypatch）。
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

import pytest

from vidlens.errors import ErrorCode, VidLensError
from vidlens.sources.douyin_ie import (
    DouyinShareIE,
    VidLensExtractorError,
    _is_valid_video_url,
    parse_share_page,
)

# ---------------------------------------------------------------------------
# 最小 HTML 模板
# ---------------------------------------------------------------------------

_SAMPLE_VIDEO_ID = "6961737553342991651"
_SAMPLE_VIDEO_URL = "https://aweme.snssdk.com/aweme/v1/playwm/?video_id=test&ratio=720p&line=0"
_SAMPLE_COVER_URL = "https://p1.douyinpic.com/img/tos-cn/sample~c5_720x720.jpeg"


def _make_router_data(
    video_id: str = _SAMPLE_VIDEO_ID,
    *,
    item_list: list[Any] | None = None,
    filter_list: list[Any] | None = None,
    page_key: str = "video_(id)/page",
) -> str:
    """生成最小 window._ROUTER_DATA HTML 片段。

    page_key 默认使用 iesdouyin.com 实测的字面量键 "video_(id)/page"。
    """
    if item_list is None:
        item_list = [
            {
                "aweme_id": video_id,
                "desc": "测试视频标题",
                "author": {"nickname": "测试用户"},
                "create_time": 1620000000,
                "video": {
                    "duration": 19782,
                    "cover": {"url_list": [_SAMPLE_COVER_URL]},
                    "play_addr": {"url_list": [_SAMPLE_VIDEO_URL]},
                },
            }
        ]
    if filter_list is None:
        filter_list = []

    data = {
        "loaderData": {
            page_key: {
                "videoInfoRes": {
                    "item_list": item_list,
                    "filter_list": filter_list,
                }
            }
        }
    }
    return f"<html><script>window._ROUTER_DATA = {json.dumps(data)}</script></html>"


# ---------------------------------------------------------------------------
# 辅助：验证视频地址
# ---------------------------------------------------------------------------


class TestIsValidVideoUrl:
    def test_snssdk_url_valid(self) -> None:
        assert _is_valid_video_url("https://aweme.snssdk.com/aweme/v1/playwm/?video_id=test")

    def test_douyinvod_url_valid(self) -> None:
        assert _is_valid_video_url("https://v9-default.douyinvod.com/video.mp4?params=x")

    def test_amemv_url_valid(self) -> None:
        assert _is_valid_video_url("https://v3.amemv.com/video.mp4")

    def test_zjcdn_url_valid(self) -> None:
        assert _is_valid_video_url("https://v19-cdn.zjcdn.com/obj/video.mp4")

    def test_http_url_invalid(self) -> None:
        assert not _is_valid_video_url("http://aweme.snssdk.com/aweme/v1/playwm/")

    def test_non_douyin_host_invalid(self) -> None:
        assert not _is_valid_video_url("https://evil.example.com/video.mp4")

    def test_subdomain_attack_invalid(self) -> None:
        assert not _is_valid_video_url("https://snssdk.com.evil.example/video.mp4")


# ---------------------------------------------------------------------------
# parse_share_page：纯函数离线测试
# ---------------------------------------------------------------------------


class TestParseSharePage:
    def test_normal_video_parsed_successfully(self) -> None:
        """Scenario: 短链作品下载成功 - 正常视频返回完整 info dict"""
        html = _make_router_data()
        info = parse_share_page(html, _SAMPLE_VIDEO_ID)

        assert info["id"] == _SAMPLE_VIDEO_ID
        assert info["title"] == "测试视频标题"
        assert info["uploader"] == "测试用户"
        assert info["duration"] == pytest.approx(19.782, abs=0.001)
        assert info["thumbnail"] == _SAMPLE_COVER_URL
        assert info["webpage_url"] == f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}"
        assert info["formats"][0]["url"] == _SAMPLE_VIDEO_URL
        assert info["formats"][0]["ext"] == "mp4"
        assert info["upload_date"] == "20210503"  # 1620000000 → Asia/Shanghai

    def test_empty_desc_uses_fallback_title(self) -> None:
        """desc 为空时 title 回退为「抖音作品 <id>」"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "",
                "video": {
                    "duration": 10000,
                    "play_addr": {"url_list": [_SAMPLE_VIDEO_URL]},
                },
            }
        ]
        html = _make_router_data(item_list=item_list)
        info = parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert info["title"] == f"抖音作品 {_SAMPLE_VIDEO_ID}"

    def test_unavailable_video_with_filter_list(self) -> None:
        """Scenario: 作品不可见 - filter_list 有记录 → VIDEO_UNAVAILABLE"""
        filter_list = [
            {
                "filter_reason": "deleted",
                "notice": "抱歉，作品不见了",
                "detail_msg": "该视频已被作者删除",
            }
        ]
        html = _make_router_data(item_list=[], filter_list=filter_list)

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        err = exc_info.value
        assert err.code == ErrorCode.VIDEO_UNAVAILABLE
        assert "抱歉，作品不见了" in err.message
        assert "该视频已被作者删除" in err.message

    def test_unavailable_video_without_filter_list_raises_download_failed(self) -> None:
        """item_list 为空且无 filter_list → DOWNLOAD_FAILED（结构异常）"""
        html = _make_router_data(item_list=[], filter_list=[])

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED

    def test_note_page_key_fallback_parses_video(self) -> None:
        """loaderData 只有 note_(id)/page 键时仍能解析视频作品"""
        html = _make_router_data(page_key="note_(id)/page")
        info = parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert info["id"] == _SAMPLE_VIDEO_ID
        assert info["duration"] == pytest.approx(19.782)

    def test_note_page_key_image_post_raises_no_video(self) -> None:
        """note_(id)/page 下的图文作品 → NO_VIDEO"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "图文作品",
                "images": [{"url_list": ["https://example.com/img.jpg"]}],
                "video": {},
            }
        ]
        html = _make_router_data(item_list=item_list, page_key="note_(id)/page")
        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.NO_VIDEO

    def test_image_post_raises_no_video(self) -> None:
        """Scenario: 图文作品 - images 非空 → NO_VIDEO"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "图文作品",
                "images": [{"url_list": ["https://example.com/img.jpg"]}],
                "video": {},
            }
        ]
        html = _make_router_data(item_list=item_list)

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        err = exc_info.value
        assert err.code == ErrorCode.NO_VIDEO
        assert "图文" in err.message

    def test_no_play_addr_raises_no_video(self) -> None:
        """play_addr.url_list 为空 → NO_VIDEO"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "视频",
                "video": {"duration": 10000, "play_addr": {"url_list": []}},
            }
        ]
        html = _make_router_data(item_list=item_list)

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.NO_VIDEO

    def test_no_router_data_raises_download_failed(self) -> None:
        """Scenario: 分享页结构变化 - 无 window._ROUTER_DATA → DOWNLOAD_FAILED"""
        html = "<html><body>页面加载中...</body></html>"

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        err = exc_info.value
        assert err.code == ErrorCode.DOWNLOAD_FAILED
        assert "改版" in err.message

    def test_invalid_json_raises_download_failed(self) -> None:
        """_ROUTER_DATA 不是合法 JSON → DOWNLOAD_FAILED"""
        html = "<html><script>window._ROUTER_DATA = {invalid json}</script></html>"

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED

    def test_missing_loader_data_key_raises_download_failed(self) -> None:
        """loaderData 缺少 video_{id}/page 键 → DOWNLOAD_FAILED"""
        data = {"loaderData": {}}
        html = f"<html><script>window._ROUTER_DATA = {json.dumps(data)}</script></html>"

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED

    def test_invalid_video_url_raises_download_failed(self) -> None:
        """Scenario: 视频地址不属于抖音 - 非法主机 → DOWNLOAD_FAILED"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "测试",
                "video": {
                    "duration": 10000,
                    "play_addr": {"url_list": ["https://evil.example.com/video.mp4"]},
                },
            }
        ]
        html = _make_router_data(item_list=item_list)

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED

    def test_http_video_url_raises_download_failed(self) -> None:
        """Scenario: 视频地址不属于抖音 - 非 https → DOWNLOAD_FAILED"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "测试",
                "video": {
                    "duration": 10000,
                    "play_addr": {"url_list": ["http://aweme.snssdk.com/video.mp4"]},
                },
            }
        ]
        html = _make_router_data(item_list=item_list)

        with pytest.raises(VidLensError) as exc_info:
            parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert exc_info.value.code == ErrorCode.DOWNLOAD_FAILED

    def test_first_valid_url_selected_from_list(self) -> None:
        """url_list 中取第一个通过校验的地址"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "测试",
                "video": {
                    "duration": 10000,
                    "play_addr": {
                        "url_list": [
                            "http://invalid.snssdk.com/video.mp4",  # HTTP → 跳过
                            "https://aweme.snssdk.com/aweme/v1/playwm/?id=1",  # 有效
                            "https://v9-default.douyinvod.com/video2.mp4",
                        ]
                    },
                },
            }
        ]
        html = _make_router_data(item_list=item_list)
        info = parse_share_page(html, _SAMPLE_VIDEO_ID)
        assert info["formats"][0]["url"] == "https://aweme.snssdk.com/aweme/v1/playwm/?id=1"


# ---------------------------------------------------------------------------
# DouyinShareIE：网络部分用 monkeypatch 覆盖
# ---------------------------------------------------------------------------


class FakeResponse:
    """模拟 urllib 响应对象（.url 属性与 close()）。"""

    instances: ClassVar[list[FakeResponse]] = []

    def __init__(self, final_url: str) -> None:
        self.url = final_url
        self.closed = False
        FakeResponse.instances.append(self)

    def close(self) -> None:
        self.closed = True


def _make_ie_with_mocks(
    redirect_url: str | None = None,
    html_content: str | None = None,
) -> DouyinShareIE:
    """创建已 monkeypatch 网络方法的 DouyinShareIE 实例。"""
    ie = DouyinShareIE()

    if redirect_url is not None:

        def _fake_request_webpage(url: str, video_id: str, **kwargs: Any) -> FakeResponse:
            return FakeResponse(redirect_url)

        ie._request_webpage = _fake_request_webpage  # type: ignore[method-assign]

    if html_content is not None:

        def _fake_download_webpage(url: str, video_id: str, **kwargs: Any) -> str:
            return html_content

        ie._download_webpage = _fake_download_webpage  # type: ignore[method-assign]

    return ie


class TestDouyinShareIE:
    def test_short_link_success(self) -> None:
        """Scenario: 短链作品下载成功 - 短链跳转到公开视频"""
        redirect_url = f"https://www.iesdouyin.com/share/video/{_SAMPLE_VIDEO_ID}/?region=CN"
        html = _make_router_data()
        ie = _make_ie_with_mocks(redirect_url=redirect_url, html_content=html)

        info = ie._real_extract("https://v.douyin.com/AbCd1234/")
        assert info["id"] == _SAMPLE_VIDEO_ID
        assert info["title"] == "测试视频标题"
        assert info["webpage_url"] == f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}"

    def test_canonical_url_success(self) -> None:
        """规范形式 www.douyin.com/video/<id> 直接走分享页，无跳转"""
        html = _make_router_data()
        ie = _make_ie_with_mocks(html_content=html)

        info = ie._real_extract(f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}")
        assert info["id"] == _SAMPLE_VIDEO_ID

    def test_short_link_redirects_to_non_douyin_raises_unsupported_url(self) -> None:
        """Scenario: 短链跳转到非抖音地址 → VidLensExtractorError(UNSUPPORTED_URL)"""
        ie = _make_ie_with_mocks(redirect_url="https://evil.example.com/page")

        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract("https://v.douyin.com/AbCd1234/")
        err = exc_info.value.vidlens_error
        assert err.code == ErrorCode.UNSUPPORTED_URL
        assert "短链接" in err.message

    def test_short_link_redirects_to_douyin_non_video_path(self) -> None:
        """短链跳转到抖音但路径不是作品路径 → UNSUPPORTED_URL"""
        ie = _make_ie_with_mocks(redirect_url="https://www.douyin.com/user/MS4wLjAB")

        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract("https://v.douyin.com/AbCd1234/")
        assert exc_info.value.vidlens_error.code == ErrorCode.UNSUPPORTED_URL

    def test_unavailable_video_raises_vidlens_extractor_error(self) -> None:
        """Scenario: 作品不可见 - parse_share_page 抛 VIDEO_UNAVAILABLE → VidLensExtractorError"""
        filter_list = [{"notice": "抱歉，作品不见了", "detail_msg": ""}]
        html = _make_router_data(item_list=[], filter_list=filter_list)
        ie = _make_ie_with_mocks(html_content=html)

        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract(f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}")
        assert exc_info.value.vidlens_error.code == ErrorCode.VIDEO_UNAVAILABLE

    def test_image_post_raises_no_video(self) -> None:
        """Scenario: 图文作品 - _real_extract 包装为 VidLensExtractorError(NO_VIDEO)"""
        item_list = [
            {
                "aweme_id": _SAMPLE_VIDEO_ID,
                "desc": "图文",
                "images": [{}],
                "video": {},
            }
        ]
        html = _make_router_data(item_list=item_list)
        ie = _make_ie_with_mocks(html_content=html)

        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract(f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}")
        assert exc_info.value.vidlens_error.code == ErrorCode.NO_VIDEO

    def test_structure_changed_raises_download_failed(self) -> None:
        """Scenario: 分享页结构变化 - 包装为 VidLensExtractorError(DOWNLOAD_FAILED)"""
        ie = _make_ie_with_mocks(html_content="<html>no data</html>")

        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract(f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}")
        assert exc_info.value.vidlens_error.code == ErrorCode.DOWNLOAD_FAILED

    def test_valid_url_matches_short_link(self) -> None:
        """_VALID_URL 匹配 v.douyin.com 短链"""
        assert DouyinShareIE.suitable("https://v.douyin.com/AbCd1234/")
        assert DouyinShareIE.suitable("https://v.douyin.com/AbCd1234")

    def test_valid_url_matches_canonical(self) -> None:
        """_VALID_URL 匹配 www.douyin.com/video/<id>"""
        assert DouyinShareIE.suitable(f"https://www.douyin.com/video/{_SAMPLE_VIDEO_ID}")

    def test_valid_url_does_not_match_live(self) -> None:
        """_VALID_URL 不匹配 live.douyin.com"""
        assert not DouyinShareIE.suitable("https://live.douyin.com/123456")

    def test_short_link_redirects_via_iesdouyin_share_note(self) -> None:
        """短链跳转到 iesdouyin.com/share/note/<id> 也合法"""
        redirect_url = f"https://www.iesdouyin.com/share/note/{_SAMPLE_VIDEO_ID}/"
        # note 路径指向图文，但这里测的是跳转校验，parse 阶段会发现是视频
        html = _make_router_data()
        ie = _make_ie_with_mocks(redirect_url=redirect_url, html_content=html)

        info = ie._real_extract("https://v.douyin.com/AbCd1234/")
        assert info["id"] == _SAMPLE_VIDEO_ID


class TestShortLinkResponseClosed:
    def test_response_closed_after_success(self) -> None:
        """短链跳转响应在取出最终地址后被关闭"""
        FakeResponse.instances.clear()
        redirect_url = f"https://www.iesdouyin.com/share/video/{_SAMPLE_VIDEO_ID}/"
        ie = _make_ie_with_mocks(redirect_url=redirect_url, html_content=_make_router_data())
        ie._real_extract("https://v.douyin.com/AbCd1234/")
        assert FakeResponse.instances and all(r.closed for r in FakeResponse.instances)

    def test_response_closed_when_redirect_rejected(self) -> None:
        """跳转目标被拒时响应同样被关闭"""
        FakeResponse.instances.clear()
        ie = _make_ie_with_mocks(redirect_url="https://evil.example/share/video/1/")
        with pytest.raises(VidLensExtractorError):
            ie._real_extract("https://v.douyin.com/AbCd1234/")
        assert FakeResponse.instances and all(r.closed for r in FakeResponse.instances)
