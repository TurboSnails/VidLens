"""测试 media/chinese.py：中文转写统一为简体（simplified-chinese-transcript）。"""

from __future__ import annotations

import logging

import pytest

from vidlens.media import chinese
from vidlens.media.chinese import is_chinese, to_simplified


@pytest.fixture(autouse=True)
def reset_converter(monkeypatch: pytest.MonkeyPatch) -> None:
    """每个测试使用独立的缓存状态。"""
    monkeypatch.setattr(chinese, "_cached", None)


@pytest.mark.parametrize(
    ("language", "expected"),
    [
        ("zh", True),
        ("zh-Hant", True),
        ("zh-Hans", True),
        ("ZH-tw", True),
        ("zh_TW", True),
        ("yue", True),
        ("en", False),
        ("en-US", False),
        ("zhuang", False),
        ("", False),
        (None, False),
    ],
)
def test_is_chinese(language: str | None, expected: bool) -> None:
    assert is_chinese(language) is expected


def test_traditional_to_simplified() -> None:
    """Scenario: 语音识别输出繁体"""
    assert to_simplified("你要設定好你自己的感覺跟目標") == "你要设定好你自己的感觉跟目标"


def test_only_glyphs_not_vocabulary() -> None:
    """只换字形，不换词汇：「軟體」→「软体」而不是「软件」。"""
    assert to_simplified("軟體") == "软体"


def test_simplified_unchanged() -> None:
    assert to_simplified("这是简体中文，English 123。") == "这是简体中文，English 123。"


def test_markup_kept_as_text() -> None:
    """Scenario: 转写文本中的标记不被解释（安全）"""
    text = "<script>alert(1)</script>這裡"
    assert to_simplified(text) == "<script>alert(1)</script>这里"


def test_conversion_error_returns_original(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Scenario: 转换出错 —— 保留原文并记录警告"""

    class _Broken:
        def convert(self, text: str) -> str:
            raise RuntimeError("boom")

    monkeypatch.setattr(chinese, "_converter", lambda: _Broken())
    with caplog.at_level(logging.WARNING, logger="vidlens.media.chinese"):
        assert to_simplified("臺北") == "臺北"
    assert "简繁转换失败" in caplog.text


def test_init_failure_logged_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """OpenCC 初始化失败：每段都返回原文，但只记录一次警告（不会每段一条）。"""
    import builtins

    real_import = builtins.__import__

    def _fail_opencc(name: str, *args: object, **kwargs: object) -> object:
        if name == "opencc":
            raise ImportError("no opencc")
        return real_import(name, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(builtins, "__import__", _fail_opencc)
    with caplog.at_level(logging.WARNING, logger="vidlens.media.chinese"):
        results = [to_simplified("臺北") for _ in range(50)]
    assert results == ["臺北"] * 50
    assert caplog.text.count("OpenCC 初始化失败") == 1
