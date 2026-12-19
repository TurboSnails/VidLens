"""测试 vidlens.sources.url.parse_input 链接解析。"""

import pytest

from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import Platform
from vidlens.sources.url import parse_input

# ---------------------------------------------------------------------------
# Scenario: 分享文案中包含链接
# ---------------------------------------------------------------------------


class TestShareTextWithUrl:
    def test_youtube_in_share_text(self) -> None:
        """Scenario: 分享文案中包含链接 - youtu.be 短链"""
        result = parse_input("看看这个 App 演示 https://youtu.be/abc123XYZ00 太酷了")
        assert result.platform == Platform.YOUTUBE
        assert result.url == "https://www.youtube.com/watch?v=abc123XYZ00"

    def test_url_followed_by_chinese_punctuation(self) -> None:
        """分享文案中 URL 后跟中文标点应被截断"""
        result = parse_input("视频：https://youtu.be/abc123XYZ00，好看")
        assert result.url == "https://www.youtube.com/watch?v=abc123XYZ00"

    def test_url_followed_by_fullwidth_paren(self) -> None:
        """URL 后跟全角括号"""
        result = parse_input("（视频）https://youtu.be/abc123XYZ00（完）")
        assert result.url == "https://www.youtube.com/watch?v=abc123XYZ00"

    def test_url_followed_by_space(self) -> None:
        """URL 后跟空格"""
        result = parse_input("https://youtu.be/abc123XYZ00 分享给你")
        assert result.url == "https://www.youtube.com/watch?v=abc123XYZ00"

    def test_x_in_share_text(self) -> None:
        """Scenario: 受支持平台 - X status 链接"""
        result = parse_input("https://x.com/someone/status/1234567890")
        assert result.platform == Platform.X
        assert result.url == "https://x.com/someone/status/1234567890"

    def test_twitter_normalized_to_x(self) -> None:
        """twitter.com status 链接规范化为 x.com"""
        result = parse_input("https://twitter.com/user123/status/9876543210")
        assert result.platform == Platform.X
        assert result.url == "https://x.com/user123/status/9876543210"

    def test_mobile_twitter(self) -> None:
        """mobile.twitter.com 应被识别为 X"""
        result = parse_input("https://mobile.twitter.com/user/status/111222333")
        assert result.platform == Platform.X
        assert result.url == "https://x.com/user/status/111222333"


# ---------------------------------------------------------------------------
# Scenario: 输入不含链接
# ---------------------------------------------------------------------------


class TestNoUrlInInput:
    def test_empty_string(self) -> None:
        """Scenario: 输入不含链接 - 空字符串"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT

    def test_whitespace_only(self) -> None:
        """只有空白"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("   \n\t  ")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT

    def test_text_without_url(self) -> None:
        """纯文字无 URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("这是一段普通文字，没有任何链接。")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT

    def test_non_http_url(self) -> None:
        """非 http/https scheme（ftp）不算 URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("ftp://example.com/video.mp4")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT

    def test_file_scheme_rejected(self) -> None:
        """Scenario: 安全 - file:// 不被接受"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("file:///etc/passwd")
        assert exc_info.value.code == ErrorCode.INVALID_INPUT


# ---------------------------------------------------------------------------
# Scenario: 受支持平台 - YouTube 各种格式
# ---------------------------------------------------------------------------


class TestYouTubeUrls:
    def test_youtube_watch(self) -> None:
        """标准 watch?v= 链接"""
        result = parse_input("https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_youtube_shorts(self) -> None:
        """/shorts/ 链接规范化"""
        result = parse_input("https://www.youtube.com/shorts/dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_youtube_live(self) -> None:
        """/live/ 链接规范化"""
        result = parse_input("https://www.youtube.com/live/dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_youtu_be_short_link(self) -> None:
        """youtu.be 短链"""
        result = parse_input("https://youtu.be/dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_m_youtube(self) -> None:
        """m.youtube.com"""
        result = parse_input("https://m.youtube.com/watch?v=dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_music_youtube(self) -> None:
        """music.youtube.com"""
        result = parse_input("https://music.youtube.com/watch?v=dQw4w9WgXcQ")
        assert result.url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

    def test_youtube_channel_page_unsupported(self) -> None:
        """频道页是 YouTube 域名但不是单个视频 → UNSUPPORTED_URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.youtube.com/@SomeChannel")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        assert "单个视频" in exc_info.value.message

    def test_youtube_playlist_unsupported(self) -> None:
        """播放列表页不是单个视频"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.youtube.com/playlist?list=PLxxx")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL


# ---------------------------------------------------------------------------
# Scenario: 已知但未支持的平台
# ---------------------------------------------------------------------------


class TestDouyinUrls:
    """抖音受支持平台场景（task 2.2 / link-resolution spec）。"""

    def test_douyin_video_url(self) -> None:
        """Scenario: 受支持平台 - www.douyin.com/video/<id>"""
        result = parse_input("https://www.douyin.com/video/6961737553342991651")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://www.douyin.com/video/6961737553342991651"

    def test_douyin_short_link(self) -> None:
        """Scenario: 抖音分享文案 - v.douyin.com 短链被识别，不访问短链"""
        result = parse_input(
            "7.43 复制打开抖音，看看【某某的作品】… https://v.douyin.com/AbCd123/ 01/01 abc:/"
        )
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://v.douyin.com/AbCd123/"

    def test_douyin_modal_id(self) -> None:
        """Scenario: 抖音网页链接 - modal_id 参数规范化"""
        result = parse_input("https://www.douyin.com/jingxuan?modal_id=6961737553342991651")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://www.douyin.com/video/6961737553342991651"

    def test_douyin_iesdouyin_share(self) -> None:
        """Scenario: 抖音网页链接 - iesdouyin.com/share/video/<id> 规范化"""
        result = parse_input("https://www.iesdouyin.com/share/video/6961737553342991651/?region=CN")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://www.douyin.com/video/6961737553342991651"

    def test_douyin_non_video_link_raises_unsupported_url(self) -> None:
        """Scenario: 抖音非作品链接 - /user/ 路径 → UNSUPPORTED_URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.douyin.com/user/MS4wLjAB")
        err = exc_info.value
        assert err.code == ErrorCode.UNSUPPORTED_URL

    def test_douyin_live_subdomain_raises_unsupported_url(self) -> None:
        """Scenario: 抖音非作品链接 - live.douyin.com 子域 → UNSUPPORTED_URL 只支持单个视频"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://live.douyin.com/123456")
        err = exc_info.value
        assert err.code == ErrorCode.UNSUPPORTED_URL
        assert "单个视频" in err.message

    def test_evil_douyin_domain_raises_unsupported_url(self) -> None:
        """Scenario: 仿冒抖音域名 - evil-douyin.com → UNSUPPORTED_URL（不是 NOT_SUPPORTED_YET）"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://evil-douyin.com/video/123")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_douyin_subdomain_attack(self) -> None:
        """Scenario: 仿冒抖音域名 - douyin.com.evil.example → UNSUPPORTED_URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://douyin.com.evil.example/video/1")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_douyin_note_url_normalized(self) -> None:
        """抖音 /note/<id> 路径规范化为 /video/<id>"""
        result = parse_input("https://www.douyin.com/note/6961737553342991651")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://www.douyin.com/video/6961737553342991651"

    def test_no_network_request_for_short_link(self) -> None:
        """Scenario: 抖音分享文案 - 识别阶段不访问短链（parse_input 是纯函数）"""
        # parse_input 是纯函数不发 HTTP 请求；短链在获取阶段才跟随跳转
        result = parse_input("https://v.douyin.com/TestCode12/")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://v.douyin.com/TestCode12/"


class TestUnsupportedKnownPlatforms:
    def test_weixin_channels(self) -> None:
        """微信视频号"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://channels.weixin.qq.com/playlist/p/example")
        assert exc_info.value.code == ErrorCode.PLATFORM_NOT_SUPPORTED_YET
        assert "微信视频号" in exc_info.value.message

    def test_xiaohongshu(self) -> None:
        """小红书"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.xiaohongshu.com/explore/abc")
        assert exc_info.value.code == ErrorCode.PLATFORM_NOT_SUPPORTED_YET
        assert "小红书" in exc_info.value.message

    def test_xhslink(self) -> None:
        """xhslink.com"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://xhslink.com/abc123")
        assert exc_info.value.code == ErrorCode.PLATFORM_NOT_SUPPORTED_YET

    # Issue 1: 子域名匹配
    def test_www_douyin_subdomain_now_supported(self) -> None:
        """Issue 1: www.douyin.com 现在已受支持（task 2.2 后不再返回 NOT_SUPPORTED_YET）"""
        result = parse_input("https://www.douyin.com/video/7301234567890")
        assert result.platform == Platform.DOUYIN
        assert result.url == "https://www.douyin.com/video/7301234567890"

    def test_weixin_qq_non_channels_not_matched(self) -> None:
        """Issue 1: weixin.qq.com（非 channels 子域）不属于微信视频号"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://weixin.qq.com/some/path")
        # 不是视频号，但仍是未知域名 → UNSUPPORTED_URL（不是 PLATFORM_NOT_SUPPORTED_YET）
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_channels_weixin_subdomain_matched(self) -> None:
        """Issue 1: sub.channels.weixin.qq.com 应匹配微信视频号"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://channels.weixin.qq.com/video/example")
        assert exc_info.value.code == ErrorCode.PLATFORM_NOT_SUPPORTED_YET
        assert "微信视频号" in exc_info.value.message

    def test_evil_douyin_not_matched(self) -> None:
        """Issue 1: evil-douyin.com 不属于抖音（后缀匹配精确到 .douyin.com）→ UNSUPPORTED_URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://evil-douyin.com/video/123")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_douyin_com_in_subdomain_attack(self) -> None:
        """Issue 1: douyin.com.evil.com 不属于抖音"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://douyin.com.evil.com/video/123")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        # 不应匹配到 douyin 处理器（精确主机名匹配，evil.com 结尾不匹配）


# ---------------------------------------------------------------------------
# Scenario: 不支持的网站（白名单外）
# ---------------------------------------------------------------------------


class TestUnsupportedWebsite:
    def test_example_com(self) -> None:
        """Scenario: 不支持的网站 - example.com"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://example.com/video.mp4")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_localhost_rejected(self) -> None:
        """Scenario: 安全 - localhost URL 不被交给下载器"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("http://127.0.0.1:8000/")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_evil_youtube_domain(self) -> None:
        """evil-youtube.com 不属于 YouTube"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://evil-youtube.com/watch?v=abc123XYZ00")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_youtube_in_subdomain_attack(self) -> None:
        """youtube.com.evil.com 不属于 YouTube"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://youtube.com.evil.com/watch?v=abc123XYZ00")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_evil_x_domain(self) -> None:
        """Issue 1: evil-x.com 不属于 X"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://evil-x.com/user/status/123")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_x_com_evil_subdomain_attack(self) -> None:
        """Issue 1: x.com.evil.com 不属于 X（受支持平台仍精确匹配）"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://x.com.evil.com/user/status/123")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL

    def test_no_network_request_for_unsupported(self) -> None:
        """白名单外 URL，parse_input 纯解析不会触发任何网络请求（函数本身无 IO）"""
        # 这个测试本身就是验证：parse_input 是纯函数，不需要 mock
        with pytest.raises(VidLensError) as exc_info:
            parse_input("http://127.0.0.1:8000/api")
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL


# ---------------------------------------------------------------------------
# 多 URL 输入：取第一个已知平台 URL
# ---------------------------------------------------------------------------


class TestMultipleUrls:
    def test_known_platform_url_found_first(self) -> None:
        """文本中第一个已知平台 URL 被选中，忽略前面的未知 URL"""
        result = parse_input("先看 https://example.com/video 再看 https://youtu.be/dQw4w9WgXcQ 吧")
        assert result.platform == Platform.YOUTUBE
        assert "dQw4w9WgXcQ" in result.url

    def test_unknown_url_before_known_platform_first_known_wins(self) -> None:
        """未知 URL 在前，已知平台 URL 在后，取已知平台"""
        result = parse_input(
            "https://random.site/video https://www.youtube.com/watch?v=abc1234ABCD"
        )
        assert result.platform == Platform.YOUTUBE

    def test_first_supported_platform_wins_over_later_unknown(self) -> None:
        """抖音已受支持：抖音 URL 在前，返回 ResolvedLink（而非错误）"""
        result = parse_input(
            "https://www.douyin.com/video/6961737553342991651 https://example.com/v"
        )
        assert result.platform == Platform.DOUYIN

    def test_first_unsupported_platform_wins_over_later_unknown(self) -> None:
        """已知未支持平台 URL 在前，优先返回 PLATFORM_NOT_SUPPORTED_YET"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.xiaohongshu.com/explore/abc https://example.com/v")
        assert exc_info.value.code == ErrorCode.PLATFORM_NOT_SUPPORTED_YET


# ---------------------------------------------------------------------------
# B 站（add-bilibili）
# ---------------------------------------------------------------------------


class TestBilibili:
    def test_video_link_on_mobile(self) -> None:
        """Scenario: B 站视频链接 - m.bilibili.com 带 p 与分享参数"""
        result = parse_input("https://m.bilibili.com/video/BV1bK411W797?p=2&share_source=copy_web")
        assert result.platform == Platform.BILIBILI
        assert result.url == "https://www.bilibili.com/video/BV1bK411W797?p=2"

    def test_video_link_strips_tracking(self) -> None:
        """Scenario: B 站视频链接 - 去掉 p 以外的查询参数"""
        result = parse_input("https://www.bilibili.com/video/BV1bK411W797/?spm_id_from=333.1007")
        assert result.platform == Platform.BILIBILI
        assert result.url == "https://www.bilibili.com/video/BV1bK411W797"

    def test_av_link(self) -> None:
        """Scenario: B 站 av 号链接"""
        result = parse_input("https://www.bilibili.com/video/AV8903802/")
        assert result.platform == Platform.BILIBILI
        assert result.url == "https://www.bilibili.com/video/av8903802"

    def test_share_text_with_b23(self) -> None:
        """Scenario: B 站分享文案 - 识别 b23.tv 短链，识别阶段不联网（parse_input 是纯函数）"""
        result = parse_input("【物语中的人物是如何吐槽自己的OP的-哔哩哔哩】 https://b23.tv/AbCd123")
        assert result.platform == Platform.BILIBILI
        assert result.url == "https://b23.tv/AbCd123"

    @pytest.mark.parametrize(
        "url",
        [
            "https://www.bilibili.com/bangumi/play/ep123",
            "https://www.bilibili.com/cheese/play/ep1",
            "https://space.bilibili.com/123",
            "https://live.bilibili.com/123",
            "https://t.bilibili.com/123",
            "https://www.bilibili.com/",
            "https://b23.tv/abc",
        ],
    )
    def test_non_video_links_rejected(self, url: str) -> None:
        """Scenario: B 站非视频链接 → UNSUPPORTED_URL，提示只支持单个视频"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input(url)
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        assert "单个视频" in exc_info.value.message

    @pytest.mark.parametrize("p", ["abc", "0"])
    def test_invalid_p_ignored(self, p: str) -> None:
        """Scenario: B 站非法分 P 参数"""
        result = parse_input(f"https://www.bilibili.com/video/BV1bK411W797?p={p}")
        assert result.url == "https://www.bilibili.com/video/BV1bK411W797"

    @pytest.mark.parametrize(
        "url",
        [
            "https://bilibili.com.evil.example/video/BV1bK411W797",
            "https://evil-bilibili.com/video/BV1bK411W797",
            "https://evilb23.tv/AbCd123",
            "https://www.bilibili.com@evil.example/video/BV1bK411W797",
        ],
    )
    def test_spoofed_domains(self, url: str) -> None:
        """Scenario: 仿冒 B 站域名 → 通用 UNSUPPORTED_URL"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input(url)
        assert exc_info.value.code == ErrorCode.UNSUPPORTED_URL
        assert "B 站" in exc_info.value.message  # 通用提示列出受支持平台

    def test_single_video_hint_is_platform_neutral(self) -> None:
        """单视频提示不再只举 YouTube / X 的例子"""
        with pytest.raises(VidLensError) as exc_info:
            parse_input("https://www.bilibili.com/bangumi/play/ep123")
        assert "watch?v=" not in exc_info.value.message
