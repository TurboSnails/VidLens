"""测试 analysis/schema_util.py 与 analysis/parts.py。"""

from __future__ import annotations

import base64
from typing import Any

import pytest

from vidlens.analysis.parts import ImagePart, TextPart, image_extension, to_prompt_parts
from vidlens.analysis.schema_util import strict_json_schema
from vidlens.analysis_schema import VideoAnalysis


def _objects(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        if node.get("type") == "object":
            found.append(node)
        for value in node.values():
            found.extend(_objects(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_objects(item))
    return found


def test_every_object_is_strict() -> None:
    schema = strict_json_schema(VideoAnalysis)
    objects = _objects(schema)
    assert len(objects) > 5
    for obj in objects:
        assert obj["additionalProperties"] is False
        assert obj["required"] == list(obj["properties"])


def test_ref_has_no_siblings_and_no_title_or_default() -> None:
    def walk(node: Any, parent_key: str = "") -> None:
        if isinstance(node, dict):
            if "$ref" in node:
                assert list(node) == ["$ref"]
            if parent_key not in ("properties", "$defs"):
                assert "title" not in node
                assert "default" not in node
            for key, value in node.items():
                walk(value, key)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(strict_json_schema(VideoAnalysis))


def test_property_named_title_kept() -> None:
    """属性名 title（如 KeyPoint.title）不能被当成注释关键字删掉"""
    key_point = strict_json_schema(VideoAnalysis)["$defs"]["KeyPoint"]
    assert "title" in key_point["properties"]
    assert "title" in key_point["required"]


def test_nullable_kept() -> None:
    project = strict_json_schema(VideoAnalysis)["properties"]["project"]
    assert {"type": "null"} in project["anyOf"]


def test_to_prompt_parts_round_trip() -> None:
    data = b"\xff\xd8jpeg"
    blocks: list[dict[str, object]] = [
        {"type": "text", "text": "说明"},
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/jpeg",
                "data": base64.standard_b64encode(data).decode(),
            },
        },
    ]
    assert to_prompt_parts(blocks) == [TextPart("说明"), ImagePart(data, "image/jpeg")]


def test_to_prompt_parts_unknown_block() -> None:
    with pytest.raises(ValueError):
        to_prompt_parts([{"type": "audio"}])


def test_image_extension() -> None:
    assert image_extension("image/png") == ".png"
    assert image_extension("image/unknown") == ".jpg"
