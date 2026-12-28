"""参数取值规范化与覆盖校验。

recipe 的参数值可能是字符串形式的整数（``{"type": "unsignedInteger", "value": "11"}``），
这里统一按声明类型转换为引擎使用的 Python 值，并校验 min/max/enum 约束。
"""

from __future__ import annotations

from typing import Any

from .base import OperatorDef, ParamSpec


class ParamValidationError(Exception):
    def __init__(self, errors: list[dict[str, Any]]) -> None:
        super().__init__("参数校验失败")
        self.errors = errors


_TRUE = {"true", "1", "yes", "on", "是"}
_FALSE = {"false", "0", "no", "off", "否", ""}


def coerce_by_recipe_type(recipe_type: str | None, value: Any) -> Any:
    """按 recipe 声明的 type 字段转换值；未知类型原样返回。"""
    if value is None:
        return None
    kind = (recipe_type or "").lower()
    try:
        if kind in ("unsignedinteger", "integer", "int", "long"):
            if isinstance(value, bool):
                return int(value)
            if isinstance(value, str):
                text = value.strip()
                return int(text) if text else 0
            return int(value)
        if kind in ("floatingpoint", "float", "double", "number"):
            if isinstance(value, str):
                text = value.strip()
                return float(text) if text else 0.0
            return float(value)
        if kind in ("boolean", "bool"):
            if isinstance(value, str):
                return value.strip().lower() in _TRUE
            return bool(value)
        if kind in ("string", "text"):
            return value if isinstance(value, str) else str(value)
    except (TypeError, ValueError):
        return value
    return value


def coerce_param_value(spec: ParamSpec, value: Any) -> Any:
    """按 ParamSpec 校验并转换单个参数值，失败抛 ParamValidationError。"""
    errors: list[dict[str, Any]] = []
    kind = spec.type
    result: Any = value
    try:
        if kind == "string":
            result = value if isinstance(value, str) else str(value)
        elif kind == "integer":
            if isinstance(value, bool):
                raise ValueError("布尔值不能作为整数参数")
            result = int(str(value).strip()) if isinstance(value, str) else int(value)
        elif kind == "float":
            result = float(str(value).strip()) if isinstance(value, str) else float(value)
        elif kind == "boolean":
            if isinstance(value, bool):
                result = value
            elif isinstance(value, str):
                lowered = value.strip().lower()
                if lowered in _TRUE:
                    result = True
                elif lowered in _FALSE:
                    result = False
                else:
                    raise ValueError(f"无法解析布尔值：{value!r}")
            else:
                result = bool(value)
        elif kind == "enum":
            result = value if isinstance(value, str) else str(value)
            if spec.enum_values and result not in spec.enum_values:
                errors.append(
                    {
                        "key": spec.key,
                        "code": "ENUM_INVALID",
                        "message": f"取值 {result!r} 不在允许范围内",
                        "allowed": list(spec.enum_values),
                    }
                )
        else:  # pragma: no cover - 注册表只允许上述类型
            raise ValueError(f"未知参数类型 {kind}")
    except (TypeError, ValueError) as exc:
        errors.append({"key": spec.key, "code": "TYPE_INVALID", "message": str(exc)})

    if not errors and kind in ("integer", "float"):
        if spec.min is not None and float(result) < float(spec.min):
            errors.append({"key": spec.key, "code": "MIN_VIOLATION", "message": f"取值 {result} 小于最小值 {spec.min}"})
        if spec.max is not None and float(result) > float(spec.max):
            errors.append({"key": spec.key, "code": "MAX_VIOLATION", "message": f"取值 {result} 大于最大值 {spec.max}"})

    if errors:
        raise ParamValidationError(errors)
    return result


def build_effective_params(
    definition: OperatorDef,
    recipe_params: dict[str, Any],
    overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """合并 recipe 参数、算子默认值与在线覆盖，得到本次执行生效的参数。

    ``recipe_params`` 为 ``{key: {"type": ..., "value": ...}}`` 原始结构。
    未在 schema 中声明的 recipe 参数按其 recipe type 转换后透传。
    """
    overrides = overrides or {}
    effective: dict[str, Any] = {}
    declared: set[str] = set()
    for spec in definition.params_schema:
        declared.add(spec.key)
        if spec.key in overrides:
            effective[spec.key] = coerce_param_value(spec, overrides[spec.key])
            continue
        raw = recipe_params.get(spec.key)
        if raw is None:
            effective[spec.key] = spec.default
            continue
        if isinstance(raw, dict) and ("value" in raw or "type" in raw):
            value = coerce_by_recipe_type(raw.get("type"), raw.get("value"))
        else:
            value = raw
        try:
            effective[spec.key] = coerce_param_value(spec, value)
        except ParamValidationError:
            effective[spec.key] = spec.default

    for key, raw in recipe_params.items():
        if key in declared:
            continue
        if isinstance(raw, dict) and ("value" in raw or "type" in raw):
            effective[key] = coerce_by_recipe_type(raw.get("type"), raw.get("value"))
        else:
            effective[key] = raw
    return effective


def validate_overrides(definition: OperatorDef, values: dict[str, Any]) -> dict[str, Any]:
    """批量校验覆盖值，全部通过才返回转换结果，否则抛 ParamValidationError。"""
    errors: list[dict[str, Any]] = []
    out: dict[str, Any] = {}
    for key, value in values.items():
        spec = definition.param(key)
        if spec is None:
            errors.append({"key": key, "code": "PARAM_UNKNOWN", "message": f"算子 {definition.op_id} 未声明参数 {key}"})
            continue
        try:
            out[key] = coerce_param_value(spec, value)
        except ParamValidationError as exc:
            errors.extend(exc.errors)
    if errors:
        raise ParamValidationError(errors)
    return out
