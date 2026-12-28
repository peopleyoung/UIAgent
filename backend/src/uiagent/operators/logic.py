"""逻辑与数据类算子：condition-check / format-text / string-compare / logic-operation /
value-convert / variable-calculation。"""

from __future__ import annotations

import json
import re
from typing import Any

from .base import (
    OperatorContext,
    OperatorError,
    OperatorResult,
    ParamSpec,
    PortSpec,
    ValueType,
    register_operator,
)
from .safe_expr import ExpressionError, evaluate

_TEMPLATE_TOKEN = re.compile(r"<([A-Za-z_][A-Za-z0-9_]*)(?:\(([^)]*)\))?>")
_ESCAPES = {"\\r": "\r", "\\n": "\n", "\\t": "\t", "\\\\": "\\"}


def render_scalar(value: Any) -> str:
    """把端口值渲染为文本：布尔统一为 ``true``/``false``（与配方期望文本一致）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if value == int(value):
            return str(int(value))
        return repr(round(value, 6))
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def unescape_template(text: str) -> str:
    out = text
    for token, replacement in _ESCAPES.items():
        out = out.replace(token, replacement)
    return out


def apply_format(value: Any, fmt: str) -> str:
    try:
        return fmt % value
    except (TypeError, ValueError):
        return render_scalar(value)


# --------------------------------------------------------------------------- condition-check

_CONDITION_PARAMS = (
    ParamSpec("conditions", "条件列表", "string", "", description="每行一条：端口名,下限,上限（含边界）。"),
    ParamSpec(
        "mode", "判定模式", "enum", "all", enum_values=("all", "any"), description="all 全部满足；any 任一满足。"
    ),
    ParamSpec("result_text", "结果文本", "string", "{条件项结果}", description="仅用于显示，{条件项结果} 会被替换。"),
    ParamSpec("font_size", "字号", "float", 250.0),
    ParamSpec("opacity", "不透明度", "float", 1.0, min=0, max=1),
    ParamSpec("ok_color", "OK 颜色", "string", "102,255,0"),
    ParamSpec("ng_color", "NG 颜色", "string", "255,0,0"),
    ParamSpec("text_x", "文本 X", "float", 0.0),
    ParamSpec("text_y", "文本 Y", "float", 0.0),
)


@register_operator(
    op_id="indusmind.condition-check",
    contract_version=3,
    display_name="条件判定",
    description="按条件列表比较输入数值，输出 OK/NG 布尔结果。",
    params_schema=_CONDITION_PARAMS,
    input_ports=(PortSpec("integer1", "整数输入", ValueType.INTEGER, "待判定的数值"),),
    output_ports=(PortSpec("ok_ng", "判定结果", ValueType.BOOLEAN, "true 表示 OK，false 表示 NG"),),
    intermediate_ports=(
        PortSpec("detail", "条件明细", ValueType.JSON, "每条条件的端口、取值、上下限与结果"),
        PortSpec("result_text", "结果文本", ValueType.STRING, "按 result_text 模板渲染的文本"),
    ),
)
def condition_check(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    raw = str(params.get("conditions", ""))
    mode = params.get("mode", "all")
    detail: list[dict[str, Any]] = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 3:
            raise OperatorError(
                "PARAM_INVALID",
                f"条件行格式应为 端口,下限,上限：{line!r}",
                {"param": "conditions", "line": line},
            )
        port, low_text, high_text = parts[0], parts[1], parts[2]
        try:
            low = float(low_text)
            high = float(high_text)
        except ValueError as exc:
            raise OperatorError(
                "PARAM_INVALID", f"条件行上下限不是数字：{line!r}", {"param": "conditions", "line": line}
            ) from exc
        value = inputs.get(port)
        if value is None:
            raise OperatorError("INPUT_MISSING", f"条件引用的输入端口 {port} 没有值", {"port": port})
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise OperatorError("INPUT_TYPE_INVALID", f"输入端口 {port} 不是数值：{value!r}", {"port": port}) from exc
        passed = low <= numeric <= high
        detail.append({"port": port, "value": numeric, "min": low, "max": high, "pass": passed})

    if not detail:
        raise OperatorError("PARAM_INVALID", "conditions 为空，无法判定", {"param": "conditions"})

    ok = all(item["pass"] for item in detail) if mode == "all" else any(item["pass"] for item in detail)
    template = str(params.get("result_text", "{条件项结果}"))
    text = template.replace("{条件项结果}", "OK" if ok else "NG")
    return OperatorResult(
        outputs={"ok_ng": ok},
        intermediates={"detail": detail, "result_text": text},
        ok_ng=ok,
    )


# --------------------------------------------------------------------------- format-text

_FORMAT_PARAMS = (
    ParamSpec("items", "模板", "string", "", description="尖括号模板：<端口名> 或 <端口名(%0d)>。"),
    ParamSpec("separator", "分隔符", "string", ";", description="保留字段。"),
    ParamSpec("element_separator", "元素分隔符", "string", ",", description="保留字段。"),
    ParamSpec("array_separator", "数组分隔符", "string", "0", description="保留字段。"),
    ParamSpec(
        "end_type", "结束符类型", "string", "none", description="保留字段，结束符由 send-data 的 end_info 控制。"
    ),
    ParamSpec("hex_output", "十六进制输出", "boolean", False),
    ParamSpec("result_text", "结果文本", "string", "{格式化结果}", description="仅用于显示。"),
    ParamSpec("font_size", "字号", "float", 250.0),
    ParamSpec("opacity", "不透明度", "float", 1.0, min=0, max=1),
    ParamSpec("ok_color", "OK 颜色", "string", "102,255,0"),
    ParamSpec("ng_color", "NG 颜色", "string", "255,0,0"),
    ParamSpec("text_x", "文本 X", "float", 0.0),
    ParamSpec("text_y", "文本 Y", "float", 0.0),
)


@register_operator(
    op_id="indusmind.format-text",
    contract_version=1,
    display_name="格式化文本",
    description="按尖括号模板把输入端口值渲染成文本，支持 %d/%.2f/%s 等格式说明。",
    params_schema=_FORMAT_PARAMS,
    input_ports=(
        PortSpec("text1", "文本输入", ValueType.STRING, "文本占位"),
        PortSpec("integer1", "整数 1", ValueType.INTEGER, "整数占位"),
        PortSpec("integer2", "整数 2", ValueType.INTEGER, "整数占位"),
        PortSpec("integer3", "整数 3", ValueType.INTEGER, "整数占位"),
        PortSpec("float1", "浮点 1", ValueType.NUMBER, "浮点占位"),
    ),
    output_ports=(PortSpec("text", "文本", ValueType.STRING, "渲染后的文本"),),
    intermediate_ports=(PortSpec("used_ports", "使用端口", ValueType.JSON, "模板引用到的端口与是否存在"),),
)
def format_text(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    template = str(params.get("items", ""))
    if not template:
        raise OperatorError("PARAM_INVALID", "items 模板为空", {"param": "items"})

    warnings: list[str] = []
    used: list[dict[str, Any]] = []

    def replace(match: re.Match[str]) -> str:
        port = match.group(1)
        fmt = match.group(2)
        value = inputs.get(port)
        used.append({"port": port, "present": value is not None})
        if value is None:
            warnings.append(f"模板引用的端口 {port} 没有值，已替换为空串")
            return ""
        if fmt:
            return apply_format(value, fmt)
        return render_scalar(value)

    text = _TEMPLATE_TOKEN.sub(replace, unescape_template(template))
    return OperatorResult(outputs={"text": text}, intermediates={"used_ports": used}, warnings=warnings)


# --------------------------------------------------------------------------- string-compare

_COMPARE_PARAMS = (
    ParamSpec("expected", "期望值", "string", ""),
    ParamSpec(
        "mode",
        "比较模式",
        "enum",
        "all-equal",
        enum_values=("all-equal", "equal", "contains", "starts-with", "ends-with", "not-equal"),
        description="all-equal/equal 为整串相等。",
    ),
    ParamSpec("ignore_case", "忽略大小写", "boolean", True),
)


@register_operator(
    op_id="indusmind.string-compare",
    contract_version=1,
    display_name="字符串比较",
    description="比较输入字符串与期望值，输出布尔结果。",
    params_schema=_COMPARE_PARAMS,
    input_ports=(PortSpec("input1", "输入文本", ValueType.STRING, "待比较的字符串"),),
    output_ports=(PortSpec("result", "比较结果", ValueType.BOOLEAN, "true 表示匹配"),),
    intermediate_ports=(PortSpec("actual", "实际值", ValueType.STRING, "实际参与比较的字符串"),),
)
def string_compare(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    value = inputs.get("input1")
    if value is None:
        raise OperatorError("INPUT_MISSING", "缺少输入端口 input1", {"port": "input1"})
    actual = render_scalar(value).strip()
    expected = str(params.get("expected", "")).strip()
    mode = params.get("mode", "all-equal")
    if params.get("ignore_case", True):
        left, right = actual.lower(), expected.lower()
    else:
        left, right = actual, expected

    if mode in ("all-equal", "equal"):
        result = left == right
    elif mode == "not-equal":
        result = left != right
    elif mode == "contains":
        result = right in left
    elif mode == "starts-with":
        result = left.startswith(right)
    elif mode == "ends-with":
        result = left.endswith(right)
    else:  # pragma: no cover - enum 已约束
        raise OperatorError("PARAM_INVALID", f"未知比较模式：{mode}", {"param": "mode", "value": mode})

    return OperatorResult(outputs={"result": bool(result)}, intermediates={"actual": actual})


# --------------------------------------------------------------------------- logic-operation

_LOGIC_PARAMS = (
    ParamSpec("operation", "逻辑运算", "enum", "and", enum_values=("and", "or", "not", "xor", "nand", "nor")),
)


@register_operator(
    op_id="indusmind.logic-operation",
    contract_version=2,
    display_name="逻辑运算",
    description="对多个布尔输入做逻辑组合。",
    params_schema=_LOGIC_PARAMS,
    input_ports=(
        PortSpec("operand1", "操作数 1", ValueType.BOOLEAN, "布尔输入"),
        PortSpec("operand2", "操作数 2", ValueType.BOOLEAN, "布尔输入"),
        PortSpec("operand3", "操作数 3", ValueType.BOOLEAN, "布尔输入"),
    ),
    output_ports=(PortSpec("result", "结果", ValueType.BOOLEAN, "逻辑运算结果"),),
    intermediate_ports=(PortSpec("operands", "操作数", ValueType.JSON, "参与运算的操作数取值"),),
)
def logic_operation(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    operation = params.get("operation", "and")
    warnings: list[str] = []
    operands: list[bool] = []
    for port in ("operand1", "operand2", "operand3"):
        value = inputs.get(port)
        if value is None:
            if operation == "not" and port != "operand1":
                continue
            warnings.append(f"操作数 {port} 没有值，按 false 处理")
            operands.append(False)
        else:
            operands.append(bool(value))

    if operation == "and":
        result = all(operands)
    elif operation == "or":
        result = any(operands)
    elif operation == "not":
        result = not operands[0]
    elif operation == "xor":
        result = sum(1 for o in operands if o) % 2 == 1
    elif operation == "nand":
        result = not all(operands)
    elif operation == "nor":
        result = not any(operands)
    else:  # pragma: no cover
        raise OperatorError("PARAM_INVALID", f"未知逻辑运算：{operation}", {"param": "operation"})

    return OperatorResult(
        outputs={"result": bool(result)},
        intermediates={"operands": operands},
        warnings=warnings,
    )


# --------------------------------------------------------------------------- value-convert

_CONVERT_PARAMS = (
    ParamSpec("target_type", "目标类型", "enum", "int", enum_values=("int", "float", "string", "bool")),
    ParamSpec("decimals", "小数位", "integer", 6, min=0, max=12),
    ParamSpec("hex_prefix", "十六进制前缀", "boolean", False),
)


@register_operator(
    op_id="indusmind.value-convert",
    contract_version=1,
    display_name="数值转换",
    description="在字符串/整数/浮点/布尔之间转换；非法输入取安全默认值并给出警告。",
    params_schema=_CONVERT_PARAMS,
    input_ports=(
        PortSpec("in_text", "文本输入", ValueType.STRING, "字符串输入"),
        PortSpec("in_int", "整数输入", ValueType.INTEGER, "整数输入"),
        PortSpec("in_bool", "布尔输入", ValueType.BOOLEAN, "布尔输入"),
    ),
    output_ports=(
        PortSpec("out_int", "整数输出", ValueType.INTEGER, "整数结果"),
        PortSpec("out_float", "浮点输出", ValueType.NUMBER, "浮点结果（不做取整）"),
        PortSpec("out_string", "文本输出", ValueType.STRING, "字符串结果"),
    ),
    intermediate_ports=(PortSpec("source_value", "源值", ValueType.JSON, "实际参与转换的输入值"),),
)
def value_convert(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    target = params.get("target_type", "int")
    decimals = int(params.get("decimals", 6))
    warnings: list[str] = []

    source: Any = None
    source_port = None
    for port in ("in_text", "in_int", "in_bool"):
        if inputs.get(port) is not None:
            source = inputs[port]
            source_port = port
            break
    if source is None:
        raise OperatorError("INPUT_MISSING", "没有任何输入端口有值", {"ports": ["in_text", "in_int", "in_bool"]})

    text = render_scalar(source).strip()
    number: float | int
    if isinstance(source, bool):
        number = 1 if source else 0
    else:
        try:
            number = int(text)
        except ValueError:
            try:
                number = float(text)
            except ValueError:
                warnings.append(f"输入 {text!r} 无法转换为数值，out_int 取安全默认值 0")
                number = 0

    out_float = float(number)
    if target == "int":
        out_int: int = int(number)
        out_string = str(out_int)
    elif target == "float":
        out_int = int(number)
        out_string = f"{out_float:.{decimals}f}"
    elif target == "bool":
        out_int = 1 if number else 0
        out_string = "true" if number else "false"
    else:  # string
        out_int = int(number)
        if params.get("hex_prefix"):
            out_string = hex(int(number))
        elif isinstance(number, float) and not float(number).is_integer():
            out_string = f"{number:.{decimals}f}"
        else:
            out_string = str(int(number))

    return OperatorResult(
        outputs={"out_int": out_int, "out_float": out_float, "out_string": out_string},
        intermediates={"source_value": {"port": source_port, "value": source}},
        warnings=warnings,
    )


# --------------------------------------------------------------------------- variable-calculation

_CALC_PARAMS = (
    ParamSpec(
        "expression",
        "表达式",
        "string",
        "",
        description="安全表达式，支持 <端口名> 变量与 if/min/max/abs/round 等函数。",
    ),
    ParamSpec("name", "变量名", "string", "", description="结果同步写入的全局变量名（不存在则动态创建）。"),
    ParamSpec("output_type", "输出类型", "enum", "int", enum_values=("int", "float")),
    ParamSpec("initial_value", "初始值", "string", "0"),
    ParamSpec("initialize", "初始化", "boolean", False, description="true 时先把同名全局变量重置为 initial_value。"),
    ParamSpec("result_text", "结果文本", "string", "{结果显示}"),
    ParamSpec("font_size", "字号", "float", 10.0),
    ParamSpec("opacity", "不透明度", "float", 1.0, min=0, max=1),
    ParamSpec("ok_color", "OK 颜色", "string", "102,255,0"),
    ParamSpec("ng_color", "NG 颜色", "string", "255,0,0"),
    ParamSpec("text_x", "文本 X", "float", 0.0),
    ParamSpec("text_y", "文本 Y", "float", 0.0),
)


@register_operator(
    op_id="indusmind.variable-calculation",
    contract_version=1,
    display_name="变量计算",
    description="用安全表达式求值并把结果写入同名全局变量。",
    params_schema=_CALC_PARAMS,
    input_ports=(
        PortSpec("integer1", "整数 1", ValueType.INTEGER, "表达式变量"),
        PortSpec("integer2", "整数 2", ValueType.INTEGER, "表达式变量"),
    ),
    output_ports=(
        PortSpec("out_int", "整数结果", ValueType.INTEGER, "整数结果"),
        PortSpec("out_float", "浮点结果", ValueType.NUMBER, "浮点结果"),
    ),
    intermediate_ports=(PortSpec("expression_value", "表达式值", ValueType.NUMBER, "表达式原始求值结果"),),
)
def variable_calculation(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    expression = str(params.get("expression", ""))
    if not expression:
        raise OperatorError("PARAM_INVALID", "expression 为空", {"param": "expression"})

    name = str(params.get("name", "")).strip()
    warnings: list[str] = []

    # initialize 必须先落盘再取变量表：否则初始值会立刻被"按旧基数算出的结果"覆盖。
    if params.get("initialize") and name:
        try:
            ctx.services.globals.set(name, float(str(params.get("initial_value", "0"))))
        except (TypeError, ValueError):
            warnings.append(f"initial_value 不是数值：{params.get('initial_value')!r}")

    variables: dict[str, Any] = {}
    for port, value in inputs.items():
        variables[port] = value
    for key in ("ProductTotal", "ProductOK", "ProductNG", "ProductRate"):
        current = ctx.services.globals.get(key)
        if current is not None:
            variables.setdefault(key, current)
    if name:
        current = ctx.services.globals.get(name)
        if current is not None:
            variables.setdefault(name, current)

    try:
        value = evaluate(expression, variables)
    except ExpressionError as exc:
        raise OperatorError(exc.code, f"表达式求值失败：{exc.message}", {"expression": expression}) from exc

    if isinstance(value, bool):
        numeric: float = float(value)
    elif isinstance(value, (int, float)):
        numeric = float(value)
    else:
        raise OperatorError(
            "EXPRESSION_TYPE_INVALID",
            f"表达式结果不是数值：{value!r}",
            {"expression": expression},
        )

    if name:
        ctx.services.globals.set(name, int(numeric) if params.get("output_type", "int") == "int" else numeric)

    return OperatorResult(
        outputs={"out_int": int(numeric), "out_float": float(numeric)},
        intermediates={"expression_value": numeric},
        warnings=warnings,
    )
