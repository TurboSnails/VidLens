"""平台处理器协议与注册表。

新增平台：在新模块中实现 PlatformHandler，调用 register() 注册，url.py 主逻辑无需改动。
"""

from typing import Any, Protocol

from vidlens.models import Platform


class PlatformHandler(Protocol):
    """平台处理器协议。每个受支持或已知未支持的平台实现此协议并注册。"""

    platform: Platform
    """所属平台枚举值。"""

    domains: frozenset[str]
    """该平台的所有已知主机名（小写，不含端口，精确匹配）。"""

    extractor_names: list[str]
    """yt-dlp allowed_extractors 列表（仅受支持平台需要填写）。"""

    extra_extractors: list[Any]
    """需要通过 add_info_extractor 手动注册的 yt-dlp 提取器类（大多数平台为空列表）。"""

    def normalize(self, url: str) -> str | None:
        """把原始 URL 规范化为平台标准形式。

        - 返回规范化 URL：该链接是单个视频（受支持）。
        - 返回 None：域名匹配但不是单个视频链接（如频道页）。
        """
        ...


# 全局注册表：platform → handler
_REGISTRY: dict[Platform, "PlatformHandler"] = {}


def register(handler: "PlatformHandler") -> None:
    """注册平台处理器。"""
    _REGISTRY[handler.platform] = handler


def get_handler(platform: Platform) -> "PlatformHandler | None":
    """按平台枚举查找处理器。"""
    return _REGISTRY.get(platform)


def get_handler_for_domain(hostname: str) -> "PlatformHandler | None":
    """按主机名查找处理器；hostname 应已小写。"""
    for handler in _REGISTRY.values():
        if hostname in handler.domains:
            return handler
    return None


def all_known_domains() -> frozenset[str]:
    """返回所有已知平台域名的并集。"""
    result: set[str] = set()
    for handler in _REGISTRY.values():
        result.update(handler.domains)
    return frozenset(result)
