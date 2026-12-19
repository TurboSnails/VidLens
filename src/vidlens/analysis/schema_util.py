"""把 Pydantic 模型转成严格 JSON Schema（Codex --output-schema 与 Gemini 共用）。

严格模式要求：每个 object 都 additionalProperties=false，且全部属性都列入 required；
可空字段保留 anyOf [..., {"type": "null"}]。去掉 title 与 default 这两个注释性关键字；
$ref 不能有同级关键字，只保留 $ref 本身。
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

# 值是「名称 → 子 schema」映射的关键字（注意：其中的键是属性名，不是 schema 关键字）
_SCHEMA_MAPS = ("properties", "$defs", "definitions")
# 值是单个子 schema 的关键字
_SCHEMA_SINGLE = ("items", "not", "additionalProperties")
# 值是子 schema 列表的关键字
_SCHEMA_LISTS = ("anyOf", "oneOf", "allOf", "prefixItems")
# 去掉的注释性关键字
_DROP = ("title", "default")


def _walk(schema: Any) -> Any:
    if not isinstance(schema, dict):
        return schema
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _DROP:
            continue
        if key in _SCHEMA_MAPS and isinstance(value, dict):
            out[key] = {name: _walk(sub) for name, sub in value.items()}
        elif key in _SCHEMA_SINGLE and isinstance(value, dict):
            out[key] = _walk(value)
        elif key in _SCHEMA_LISTS and isinstance(value, list):
            out[key] = [_walk(sub) for sub in value]
        else:
            out[key] = value
    if "$ref" in out:
        # 严格模式下 $ref 不能有同级关键字（如 description）
        return {"$ref": out["$ref"]}
    if out.get("type") == "object" or "properties" in out:
        props = out.get("properties", {})
        out["additionalProperties"] = False
        out["required"] = list(props)
    return out


def strict_json_schema(model: type[BaseModel]) -> dict[str, Any]:
    """返回 model 的严格 JSON Schema。"""
    result = _walk(model.model_json_schema())
    assert isinstance(result, dict)
    return result
