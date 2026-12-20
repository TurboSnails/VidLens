"""中文转写统一为简体（simplified-chinese-transcript）。

只用 OpenCC 的 ``t2s`` 做字形转换，不做词汇转换（如「軟體」不改成「软件」），
保持说话人的原话。转换器懒加载：只有遇到中文转写才导入 opencc。
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_FAILED: Any = object()  # 初始化失败的标记：之后直接返回原文，不再重试、不再刷日志
_cached: Any = None


def is_chinese(language: str | None) -> bool:
    """语言代码是否为中文：``zh``、``zh-*`` / ``zh_*``（含 zh-Hant、zh_TW 等）或 ``yue``。"""
    if not language:
        return False
    code = language.lower()
    return code == "zh" or code.startswith(("zh-", "zh_")) or code == "yue"


def _converter() -> Any:
    """返回缓存的 OpenCC 转换器（创建后只读，可多线程共用）；初始化失败返回 _FAILED。"""
    global _cached
    if _cached is not None:
        return _cached
    with _lock:
        if _cached is None:
            try:
                import opencc

                _cached = opencc.OpenCC("t2s")
            except Exception:
                logger.warning("OpenCC 初始化失败，中文转写将保留原文", exc_info=True)
                _cached = _FAILED
        return _cached


def to_simplified(text: str) -> str:
    """繁体字形转简体；转换不可用或出错时返回原文（繁体总比转写失败好）。"""
    converter = _converter()
    if converter is _FAILED:
        return text
    try:
        return str(converter.convert(text))
    except Exception:
        logger.warning("简繁转换失败，保留原文", exc_info=True)
        return text
