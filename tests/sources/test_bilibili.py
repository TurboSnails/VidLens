"""B 站：链接规范化（canonical_video_url / 处理器）与 b23.tv 短链提取器。

覆盖 design D3、D4 与 video-acquisition 规范「B 站视频获取」的短链场景。
"""

from __future__ import annotations

from typing import Any, ClassVar

import pytest

from vidlens.errors import ErrorCode
from vidlens.models import Platform
from vidlens.sources.base import get_handler
from vidlens.sources.bilibili import bilibili_handler, canonical_video_url
from vidlens.sources.bilibili_ie import BilibiliShortIE
from vidlens.sources.douyin_ie import VidLensExtractorError

_BV = "BV1bK411W797"
_CANON = f"https://www.bilibili.com/video/{_BV}"


# ---------------------------------------------------------------------------
# canonical_video_url（纯函数，不联网）
# ---------------------------------------------------------------------------


class TestCanonicalVideoUrl:
    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            (f"https://www.bilibili.com/video/{_BV}", _CANON),
            (f"https://www.bilibili.com/video/{_BV}/", _CANON),
            (f"https://bilibili.com/video/{_BV}", _CANON),
            (f"http://www.bilibili.com/video/{_BV}", _CANON),
            (f"https://www.bilibili.com/video/{_BV}/?spm_id_from=333.1007", _CANON),
            (
                f"https://m.bilibili.com/video/{_BV}?p=2&share_source=copy_web",
                f"{_CANON}?p=2",
            ),
            (f"https://www.bilibili.com/video/{_BV}?p=1", f"{_CANON}?p=1"),
            (f"https://www.bilibili.com/video/{_BV}#reply123", _CANON),
            # 前缀大小写统一为 BV，主体区分大小写原样保留
            (f"https://www.bilibili.com/video/bv{_BV[2:]}", _CANON),
            (
                "https://www.bilibili.com/video/AV8903802/",
                "https://www.bilibili.com/video/av8903802",
            ),
            (
                "https://www.bilibili.com/video/av8903802?p=3",
                "https://www.bilibili.com/video/av8903802?p=3",
            ),
            # 主机大小写与端口（端口丢弃，规范地址固定为 https 默认端口）
            (f"https://WWW.Bilibili.COM/video/{_BV}", _CANON),
            (f"https://www.bilibili.com:8080/video/{_BV}", _CANON),
        ],
    )
    def test_video_urls(self, url: str, expected: str) -> None:
        assert canonical_video_url(url) == expected

    @pytest.mark.parametrize("p", ["abc", "0", "-1", "10000", "", "1.5"])
    def test_invalid_p_ignored(self, p: str) -> None:
        """Scenario: B 站非法分 P 参数 → 忽略 p"""
        assert canonical_video_url(f"{_CANON}?p={p}") == _CANON

    def test_multiple_p_uses_first(self) -> None:
        assert canonical_video_url(f"{_CANON}?p=2&p=5") == f"{_CANON}?p=2"

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.bilibili.com/",
            "https://www.bilibili.com/bangumi/play/ep123",
            "https://www.bilibili.com/bangumi/play/ss123",
            "https://www.bilibili.com/cheese/play/ep1",
            "https://www.bilibili.com/festival/2023honkaiimpact3gala?bvid=BV1ay4y1d77f",
            "https://www.bilibili.com/video/BV1bK411W79",  # BV 号太短
            "https://www.bilibili.com/video/BV1bK411W7977",  # BV 号太长
            "https://www.bilibili.com/video/av",
            "https://www.bilibili.com/video/xyz",
            f"https://www.bilibili.com/list/watchlater?bvid={_BV}",
            f"https://space.bilibili.com/video/{_BV}",
            f"https://live.bilibili.com/video/{_BV}",
            f"https://bilibili.com.evil.example/video/{_BV}",
            f"https://evil-bilibili.com/video/{_BV}",
            f"ftp://www.bilibili.com/video/{_BV}",
            f"https://www.bilibili.com@evil.example/video/{_BV}",
        ],
    )
    def test_non_video_urls_return_none(self, url: str) -> None:
        assert canonical_video_url(url) is None

    def test_b23_not_a_video_page(self) -> None:
        """canonical_video_url 只认视频页；b23.tv 短链由处理器 normalize 单独处理"""
        assert canonical_video_url("https://b23.tv/AbCd123") is None


# ---------------------------------------------------------------------------
# 处理器 normalize
# ---------------------------------------------------------------------------


class TestHandler:
    def test_registered(self) -> None:
        assert get_handler(Platform.BILIBILI) is bilibili_handler
        assert bilibili_handler.extractor_names == ["bilibili"]
        assert bilibili_handler.extra_extractors == [BilibiliShortIE]
        assert bilibili_handler.domains == frozenset(
            {"bilibili.com", "www.bilibili.com", "m.bilibili.com", "b23.tv"}
        )

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("https://b23.tv/AbCd123", "https://b23.tv/AbCd123"),
            ("https://b23.tv/AbCd123/", "https://b23.tv/AbCd123"),
            ("https://b23.tv/AbCd123?share_medium=android", "https://b23.tv/AbCd123"),
            ("http://b23.tv/BV1bK411W797", "https://b23.tv/BV1bK411W797"),
            (f"https://m.bilibili.com/video/{_BV}?p=2", f"{_CANON}?p=2"),
        ],
    )
    def test_normalize(self, url: str, expected: str) -> None:
        assert bilibili_handler.normalize(url) == expected

    @pytest.mark.parametrize(
        "url",
        [
            "https://b23.tv/",
            "https://b23.tv/abc",  # 太短
            "https://b23.tv/AbCd123/extra",
            "https://b23.tv/Ab-Cd123",
            "https://b23.tv/AbCdEfGhIjKlMnOpQ",  # 17 位，太长
            "https://www.bilibili.com/bangumi/play/ep123",
            "https://example.com/video/BV1bK411W797",
        ],
    )
    def test_normalize_rejects(self, url: str) -> None:
        assert bilibili_handler.normalize(url) is None


# ---------------------------------------------------------------------------
# BilibiliShortIE：网络部分用 monkeypatch 覆盖
# ---------------------------------------------------------------------------


class FakeResponse:
    """模拟 urllib 响应：只有 .url 与 close()；read 被调用即失败。"""

    instances: ClassVar[list[FakeResponse]] = []

    def __init__(self, final_url: str) -> None:
        self.url = final_url
        self.closed = False
        FakeResponse.instances.append(self)

    def close(self) -> None:
        self.closed = True

    def read(self, *args: Any) -> bytes:  # pragma: no cover - 被调用即测试失败
        raise AssertionError("不应读取短链跳转后的页面内容")


def _make_ie(final_url: str) -> BilibiliShortIE:
    ie = BilibiliShortIE()

    def _fake_request_webpage(url: str, video_id: str, **kwargs: Any) -> FakeResponse:
        return FakeResponse(final_url)

    ie._request_webpage = _fake_request_webpage  # type: ignore[method-assign]
    return ie


class TestBilibiliShortIE:
    def test_suitable(self) -> None:
        assert BilibiliShortIE.suitable("https://b23.tv/AbCd123")
        assert not BilibiliShortIE.suitable("https://b23.tv/AbCd123/extra")
        assert not BilibiliShortIE.suitable(_CANON)
        assert not BilibiliShortIE.suitable("https://evilb23.tv/AbCd123")

    def test_redirect_to_video(self) -> None:
        """Scenario: 短链视频下载成功 → 交给内置 BiliBili 提取器，保留 p"""
        ie = _make_ie(f"https://m.bilibili.com/video/{_BV}?p=2&share_medium=iphone")
        result = ie._real_extract("https://b23.tv/AbCd123")
        assert result["_type"] == "url"
        assert result["url"] == f"{_CANON}?p=2"
        assert result["ie_key"] == "BiliBili"
        assert result["id"] == _BV

    def test_redirect_to_av(self) -> None:
        ie = _make_ie("https://www.bilibili.com/video/av8903802")
        result = ie._real_extract("https://b23.tv/av8903802")
        assert result["url"] == "https://www.bilibili.com/video/av8903802"

    @pytest.mark.parametrize(
        "final_url",
        [
            "https://www.bilibili.com/bangumi/play/ep123",
            "https://live.bilibili.com/123",
            "https://space.bilibili.com/123",
            f"https://evil.example/video/{_BV}",
            f"https://bilibili.com.evil.example/video/{_BV}",
        ],
    )
    def test_redirect_to_non_video_rejected(self, final_url: str) -> None:
        """Scenario: 短链跳转到非视频页 → UNSUPPORTED_URL，不读取内容"""
        FakeResponse.instances.clear()
        ie = _make_ie(final_url)
        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract("https://b23.tv/AbCd123")
        err = exc_info.value.vidlens_error
        assert err.code == ErrorCode.UNSUPPORTED_URL
        assert "单个视频" in err.message
        assert FakeResponse.instances and all(r.closed for r in FakeResponse.instances)

    def test_no_redirect_means_invalid_link(self) -> None:
        """Scenario: 短链无效 → VIDEO_UNAVAILABLE"""
        FakeResponse.instances.clear()
        ie = _make_ie("https://b23.tv/AbCd123")
        with pytest.raises(VidLensExtractorError) as exc_info:
            ie._real_extract("https://b23.tv/AbCd123")
        err = exc_info.value.vidlens_error
        assert err.code == ErrorCode.VIDEO_UNAVAILABLE
        assert "无效或已过期" in err.message
        assert FakeResponse.instances and all(r.closed for r in FakeResponse.instances)

    def test_response_closed_on_success(self) -> None:
        FakeResponse.instances.clear()
        _make_ie(_CANON)._real_extract("https://b23.tv/AbCd123")
        assert FakeResponse.instances and all(r.closed for r in FakeResponse.instances)
