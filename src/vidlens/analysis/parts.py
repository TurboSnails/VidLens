"""与模型无关的提示词片段。

提示词内容只在 prompt.build_user_content() 中定义一次（Claude 内容块格式）；
其他分析模型用 to_prompt_parts() 转成文字片段与图片片段，保证三种模型看到的内容一致。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass


@dataclass(frozen=True)
class TextPart:
    text: str


@dataclass(frozen=True)
class ImagePart:
    data: bytes
    media_type: str


PromptPart = TextPart | ImagePart

_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}


def image_extension(media_type: str) -> str:
    """图片 MIME 类型对应的文件扩展名（未知类型按 .jpg）。"""
    return _EXTENSIONS.get(media_type, ".jpg")


def to_prompt_parts(blocks: list[dict[str, object]]) -> list[PromptPart]:
    """把 build_user_content() 的内容块转成与模型无关的片段，顺序不变。"""
    parts: list[PromptPart] = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            parts.append(TextPart(str(block["text"])))
        elif kind == "image":
            source = block["source"]
            assert isinstance(source, dict)
            parts.append(
                ImagePart(
                    data=base64.standard_b64decode(str(source["data"])),
                    media_type=str(source["media_type"]),
                )
            )
        else:
            raise ValueError(f"未知的内容块类型：{kind!r}")
    return parts
