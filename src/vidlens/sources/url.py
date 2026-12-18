"""链接解析入口：从用户输入文本中识别受支持平台的视频链接。

满足 stages.LinkParser 协议：
  parse_input(text: str) -> ResolvedLink
  失败时抛 VidLensError(INVALID_INPUT / UNSUPPORTED_URL / PLATFORM_NOT_SUPPORTED_YET)
  不发起任何网络请求。
"""

import re

import vidlens.sources.douyin
import vidlens.sources.x

# 注册平台处理器（side-effect import）
import vidlens.sources.youtube  # noqa: F401
from vidlens.errors import ErrorCode, VidLensError
from vidlens.models import PLATFORM_NAMES, SUPPORTED_PLATFORMS, Platform, ResolvedLink
from vidlens.sources.base import all_known_domains, get_handler_for_domain

# 匹配 http(s) URL，停在中文标点、全角括号、空白或行尾
# 允许普通 URL 字符（路径/查询/片段），遇到中文标点等截断
_URL_RE = re.compile(
    r"https?://"
    r"[A-Za-z0-9\-._~:/?#\[\]@!$&'()*+,;=%]+"
)

# 末尾需剔除的 ASCII 标点（右括号、引号、句号等），中文标点已由正则边界截断
_TRAILING_PUNCT = re.compile(r"[)\]}>\"'.,:;!?]+$")

# 已知未支持平台：(基础域名, Platform)
# 匹配规则：host == 基础域名  OR  host.endswith('.' + 基础域名)
# 覆盖子域（m.bilibili.com 等），同时不误判 evil-bilibili.com。
# 微信视频号只限 channels.weixin.qq.com 及其子域（不要把整个 weixin.qq.com 当视频号）。
# 注意：抖音已移至受支持平台，不再在此列出。
_UNSUPPORTED_BASE_DOMAINS: list[tuple[str, Platform]] = [
    # 微信视频号（精确：channels.weixin.qq.com，不含 weixin.qq.com）
    ("channels.weixin.qq.com", Platform.WEIXIN_CHANNELS),
    # B 站
    ("bilibili.com", Platform.BILIBILI),
    ("b23.tv", Platform.BILIBILI),
    # 小红书
    ("xiaohongshu.com", Platform.XIAOHONGSHU),
    ("xhslink.com", Platform.XIAOHONGSHU),
]


def _match_unsupported(host: str) -> Platform | None:
    """返回主机名对应的已知未支持平台，匹配精确域名或其子域；不匹配返回 None。"""
    for base, platform in _UNSUPPORTED_BASE_DOMAINS:
        if host == base or host.endswith("." + base):
            return platform
    return None


def _is_subdomain_of_known_handler(host: str) -> bool:
    """返回 True 当且仅当 host 是已注册处理器某个域名的子域（但本身不在处理器中）。

    用于拦截受支持平台的不支持子域（如 live.douyin.com），给出「只支持单个视频」的提示。
    """
    return any(host.endswith("." + domain) for domain in all_known_domains())


def _extract_urls(text: str) -> list[str]:
    """从文本中提取所有 http(s) URL，剔除末尾标点。"""
    urls = []
    for match in _URL_RE.finditer(text):
        url = match.group(0)
        url = _TRAILING_PUNCT.sub("", url)
        urls.append(url)
    return urls


def _hostname(url: str) -> str:
    """提取 URL 主机名（小写，不含端口）。"""
    # 格式已由正则保证，只需简单解析
    after_scheme = url.split("://", 1)[1]
    host_part = after_scheme.split("/")[0].split("?")[0].split("#")[0]
    return host_part.split(":")[0].lower()


def parse_input(text: str) -> ResolvedLink:
    """从用户输入文本识别受支持平台的视频链接。

    - 返回 ResolvedLink：识别成功。
    - 抛 VidLensError(INVALID_INPUT)：无 URL。
    - 抛 VidLensError(UNSUPPORTED_URL)：有 URL 但不属于任何已知平台，或已知平台但不是单视频链接。
    - 抛 VidLensError(PLATFORM_NOT_SUPPORTED_YET)：已知但 MVP 未支持的平台。
    """
    if not text or not text.strip():
        raise VidLensError(ErrorCode.INVALID_INPUT, "请输入视频链接或包含链接的分享文案。")

    urls = _extract_urls(text)
    if not urls:
        raise VidLensError(
            ErrorCode.INVALID_INPUT, "未找到 http(s) 链接，请粘贴视频链接或分享文案。"
        )

    # 遍历所有 URL，找第一个属于已知平台（受支持或未支持）的
    first_unknown_url: str | None = None

    for url in urls:
        host = _hostname(url)

        # 检查已知未支持平台（支持子域名匹配）
        _unsupported = _match_unsupported(host)
        if _unsupported is not None:
            platform = _unsupported
            name = PLATFORM_NAMES[platform]
            raise VidLensError(
                ErrorCode.PLATFORM_NOT_SUPPORTED_YET,
                f"暂不支持{name}，后续版本将陆续支持更多平台。",
            )

        # 检查受支持平台
        handler = get_handler_for_domain(host)
        if handler is not None:
            if handler.platform not in SUPPORTED_PLATFORMS:
                # handler 注册为受支持但平台枚举不在 SUPPORTED_PLATFORMS（理论上不会发生）
                name = PLATFORM_NAMES.get(handler.platform, str(handler.platform))
                raise VidLensError(
                    ErrorCode.PLATFORM_NOT_SUPPORTED_YET,
                    f"暂不支持{name}，后续版本将陆续支持更多平台。",
                )
            canonical = handler.normalize(url)
            if canonical is None:
                raise VidLensError(
                    ErrorCode.UNSUPPORTED_URL,
                    "只支持单个视频的链接（如 watch?v=、/shorts/、/status/ 等）"
                    "，不支持频道页或播放列表。",
                )
            return ResolvedLink(url=canonical, platform=handler.platform)

        # 受支持平台域名的子域但处理器不认的主机（如 live.douyin.com）→ 只支持单个视频
        if _is_subdomain_of_known_handler(host):
            raise VidLensError(
                ErrorCode.UNSUPPORTED_URL,
                "只支持单个视频的链接，该子域名暂不支持。",
            )

        # 记录第一个未知 URL
        if first_unknown_url is None:
            first_unknown_url = url

    # 没有找到已知平台 URL
    if first_unknown_url is not None:
        raise VidLensError(
            ErrorCode.UNSUPPORTED_URL,
            "该链接所属平台暂不支持，目前仅支持 YouTube、X（Twitter）和抖音视频。",
        )

    # 不应到达，但防御性处理
    raise VidLensError(ErrorCode.INVALID_INPUT, "未找到可识别的视频链接。")
