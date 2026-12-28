"""安全表达式求值器：AST 白名单 + 受限函数 + ``<端口名>`` 变量替换。

严禁裸 ``eval``/``exec``。只允许算术、比较、布尔、三元表达式与白名单函数，
属性访问、下标、推导式、lambda、import 等一律拒绝。
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from typing import Any

MAX_EXPRESSION_LENGTH = 2000
MAX_AST_NODES = 400
MAX_STRING_LENGTH = 100_000
MAX_CONTAINER_ITEMS = 10_000
MAX_NUMBER_BITS = 4096

_PORT_TOKEN = re.compile(r"<([A-Za-z_][A-Za-z0-9_]*)>")
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_IF_CALL = re.compile(r"\bif\s*\(")

# ``if`` 是 Python 关键字，配方里的 ``if(cond, a, b)`` 必须先改写成可解析的标识符。
_IF_ALIAS = "_if_fn"


class ExpressionError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _fn_if(cond: Any, when_true: Any, when_false: Any) -> Any:
    return when_true if bool(cond) else when_false


def _too_large(message: str) -> ExpressionError:
    return ExpressionError("EXPRESSION_RESULT_TOO_LARGE", message)


def _guard_value(value: Any) -> Any:
    """结果体积护栏：字符串、容器与超大整数一律拒绝，避免一次求值把内存打爆。"""
    if isinstance(value, str):
        if len(value) > MAX_STRING_LENGTH:
            raise _too_large(f"字符串结果长度 {len(value)} 超过上限 {MAX_STRING_LENGTH}")
        return value
    if isinstance(value, (list, tuple, set, frozenset, dict)):
        if len(value) > MAX_CONTAINER_ITEMS:
            raise _too_large(f"容器元素数 {len(value)} 超过上限 {MAX_CONTAINER_ITEMS}")
        return value
    if isinstance(value, int) and not isinstance(value, bool) and value.bit_length() > MAX_NUMBER_BITS:
        raise _too_large(f"整数结果位长 {value.bit_length()} 超过上限 {MAX_NUMBER_BITS}")
    return value


def _guard_repeat(sequence: Any, count: Any) -> None:
    """``sequence * count`` 在真正分配内存之前先按预期长度拒绝。"""
    if isinstance(count, bool) or not isinstance(count, int) or count <= 0:
        return
    if isinstance(sequence, str) and len(sequence) * count > MAX_STRING_LENGTH:
        raise _too_large(f"字符串重复 {count} 次后长度超过上限 {MAX_STRING_LENGTH}")
    if isinstance(sequence, (list, tuple)) and len(sequence) * count > MAX_CONTAINER_ITEMS:
        raise _too_large(f"序列重复 {count} 次后元素数超过上限 {MAX_CONTAINER_ITEMS}")


def _guard_concat(left: Any, right: Any) -> None:
    if isinstance(left, str) and isinstance(right, str) and len(left) + len(right) > MAX_STRING_LENGTH:
        raise _too_large(f"字符串拼接后长度超过上限 {MAX_STRING_LENGTH}")
    if (
        isinstance(left, (list, tuple))
        and isinstance(right, (list, tuple))
        and len(left) + len(right) > MAX_CONTAINER_ITEMS
    ):
        raise _too_large(f"序列拼接后元素数超过上限 {MAX_CONTAINER_ITEMS}")


def _fn_clamp(value: Any, low: Any, high: Any) -> Any:
    return max(low, min(high, value))


_ALLOWED_FUNCTIONS: dict[str, Callable[..., Any]] = {
    "if": _fn_if,
    _IF_ALIAS: _fn_if,
    "min": min,
    "max": max,
    "abs": abs,
    "round": round,
    "int": int,
    "float": float,
    "str": str,
    "bool": bool,
    "len": len,
    "clamp": _fn_clamp,
}

_ALLOWED_NODES: tuple[type[ast.AST], ...] = (
    ast.Expression,
    ast.BinOp,
    ast.UnaryOp,
    ast.BoolOp,
    ast.Compare,
    ast.IfExp,
    ast.Call,
    ast.Name,
    ast.Load,
    ast.Constant,
    ast.Attribute,  # 仅用于在 _eval 中显式拒绝
    ast.Subscript,
    ast.List,
    ast.Tuple,
    ast.Dict,
    ast.Set,
    ast.And,
    ast.Or,
    ast.Not,
    ast.Add,
    ast.Sub,
    ast.Mult,
    ast.Div,
    ast.FloorDiv,
    ast.Mod,
    ast.Pow,
    ast.USub,
    ast.UAdd,
    ast.Eq,
    ast.NotEq,
    ast.Lt,
    ast.LtE,
    ast.Gt,
    ast.GtE,
    ast.In,
    ast.NotIn,
    ast.keyword,
)

_FORBIDDEN_NODES = (
    ast.Attribute,
    ast.Subscript,
    ast.Lambda,
    ast.ListComp,
    ast.SetComp,
    ast.DictComp,
    ast.GeneratorExp,
    ast.Import,
    ast.ImportFrom,
    ast.Starred,
    ast.NamedExpr,
    ast.Await,
    ast.Yield,
    ast.FunctionDef,
    ast.ClassDef,
)


def substitute_ports(expression: str) -> tuple[str, list[str]]:
    """把 ``<port>`` 替换为合法标识符 ``v_port``，返回新表达式与端口名列表。"""
    names: list[str] = []

    def repl(match: re.Match[str]) -> str:
        name = match.group(1)
        names.append(name)
        return f"v_{name}"

    return _PORT_TOKEN.sub(repl, expression), names


def rewrite_if_calls(expression: str) -> str:
    """把配方风格的 ``if(...)`` 改写为 ``_if_fn(...)``，字符串字面量内的内容保持原样。"""
    out: list[str] = []
    quote = ""
    index = 0
    length = len(expression)
    while index < length:
        char = expression[index]
        if quote:
            out.append(char)
            if char == "\\" and index + 1 < length:
                out.append(expression[index + 1])
                index += 2
                continue
            if char == quote:
                quote = ""
            index += 1
            continue
        if char in "'\"":
            quote = char
            out.append(char)
            index += 1
            continue
        match = _IF_CALL.match(expression, index)
        if match:
            out.append(f"{_IF_ALIAS}(")
            index = match.end()
            continue
        out.append(char)
        index += 1
    return "".join(out)


def evaluate(expression: str, variables: dict[str, Any]) -> Any:
    """求值表达式。``variables`` 键既可以是端口名，也可以是全局变量名。"""
    if not isinstance(expression, str) or not expression.strip():
        raise ExpressionError("EXPRESSION_EMPTY", "表达式为空")
    if len(expression) > MAX_EXPRESSION_LENGTH:
        raise ExpressionError("EXPRESSION_TOO_LONG", f"表达式长度超过 {MAX_EXPRESSION_LENGTH} 字符")

    substituted, port_names = substitute_ports(expression)
    for name in port_names:
        if not _IDENTIFIER.match(name):
            raise ExpressionError("EXPRESSION_VAR_INVALID", f"非法变量名：{name}")

    try:
        tree = ast.parse(rewrite_if_calls(substituted), mode="eval")
    except SyntaxError as exc:
        raise ExpressionError("EXPRESSION_SYNTAX_ERROR", f"表达式语法错误：{exc.msg}") from exc

    nodes = list(ast.walk(tree))
    if len(nodes) > MAX_AST_NODES:
        raise ExpressionError("EXPRESSION_TOO_COMPLEX", f"表达式节点数超过 {MAX_AST_NODES}")

    for node in nodes:
        if isinstance(node, _FORBIDDEN_NODES):
            raise ExpressionError(
                "EXPRESSION_FORBIDDEN_NODE",
                f"表达式不允许使用 {type(node).__name__}",
            )
        if not isinstance(node, _ALLOWED_NODES):
            raise ExpressionError(
                "EXPRESSION_FORBIDDEN_NODE",
                f"表达式不允许使用 {type(node).__name__}",
            )
        if isinstance(node, ast.Name) and node.id.startswith("__"):
            raise ExpressionError("EXPRESSION_FORBIDDEN_NAME", f"禁止访问标识符 {node.id}")

    env: dict[str, Any] = {}
    for name in port_names:
        env[f"v_{name}"] = variables.get(name, 0)
    for key, value in variables.items():
        if _IDENTIFIER.match(key):
            env.setdefault(key, value)

    return _guard_value(_eval(tree.body, env))


def _eval(node: ast.AST, env: dict[str, Any]) -> Any:
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id not in env:
            raise ExpressionError("EXPRESSION_UNKNOWN_VAR", f"未知变量：{node.id}")
        return env[node.id]
    if isinstance(node, ast.BinOp):
        left = _eval(node.left, env)
        right = _eval(node.right, env)
        return _binop(node.op, left, right)
    if isinstance(node, ast.UnaryOp):
        operand = _eval(node.operand, env)
        if isinstance(node.op, ast.Not):
            return not bool(operand)
        if isinstance(node.op, ast.USub):
            return -operand
        if isinstance(node.op, ast.UAdd):
            return +operand
        raise ExpressionError("EXPRESSION_FORBIDDEN_NODE", f"不支持的一元运算 {type(node.op).__name__}")
    if isinstance(node, ast.BoolOp):
        if isinstance(node.op, ast.And):
            for value in node.values:
                if not bool(_eval(value, env)):
                    return False
            return True
        for value in node.values:
            if bool(_eval(value, env)):
                return True
        return False
    if isinstance(node, ast.Compare):
        left = _eval(node.left, env)
        for op, comparator in zip(node.ops, node.comparators, strict=True):
            right = _eval(comparator, env)
            if not _compare(op, left, right):
                return False
            left = right
        return True
    if isinstance(node, ast.IfExp):
        return _eval(node.body, env) if bool(_eval(node.test, env)) else _eval(node.orelse, env)
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ExpressionError("EXPRESSION_FORBIDDEN_CALL", "只允许直接调用白名单函数")
        if node.keywords:
            raise ExpressionError("EXPRESSION_FORBIDDEN_CALL", "不支持关键字参数")
        if node.func.id in ("if", _IF_ALIAS):
            # 真惰性：只求 cond，再只求被选中的那一支，另一支里的除零/越界永不发生。
            if len(node.args) != 3:
                raise ExpressionError("EXPRESSION_CALL_FAILED", "if 需要恰好 3 个参数：if(条件, 真值, 假值)")
            chosen = node.args[1] if bool(_eval(node.args[0], env)) else node.args[2]
            return _guard_value(_eval(chosen, env))
        fn = _ALLOWED_FUNCTIONS.get(node.func.id)
        if fn is None:
            raise ExpressionError("EXPRESSION_FORBIDDEN_CALL", f"函数 {node.func.id} 不在白名单内")
        args = [_eval(arg, env) for arg in node.args]
        try:
            return _guard_value(fn(*args))
        except (TypeError, ValueError) as exc:
            raise ExpressionError("EXPRESSION_CALL_FAILED", f"函数 {node.func.id} 调用失败：{exc}") from exc
    if isinstance(node, (ast.List, ast.Tuple)):
        return _guard_value([_eval(item, env) for item in node.elts])
    if isinstance(node, ast.Set):
        return _guard_value({_eval(item, env) for item in node.elts})
    if isinstance(node, ast.Dict):
        return _guard_value(
            {
                _eval(k, env) if k is not None else None: _eval(v, env)
                for k, v in zip(node.keys, node.values, strict=True)
            }
        )
    raise ExpressionError("EXPRESSION_FORBIDDEN_NODE", f"不支持的表达式节点 {type(node).__name__}")


def _binop(op: ast.operator, left: Any, right: Any) -> Any:
    try:
        if isinstance(op, ast.Add):
            _guard_concat(left, right)
            return _guard_value(left + right)
        if isinstance(op, ast.Sub):
            return _guard_value(left - right)
        if isinstance(op, ast.Mult):
            _guard_repeat(left, right)
            _guard_repeat(right, left)
            return _guard_value(left * right)
        if isinstance(op, ast.Div):
            if right == 0:
                raise ExpressionError("EXPRESSION_DIV_BY_ZERO", "除数为 0")
            return _guard_value(left / right)
        if isinstance(op, ast.FloorDiv):
            if right == 0:
                raise ExpressionError("EXPRESSION_DIV_BY_ZERO", "除数为 0")
            return _guard_value(left // right)
        if isinstance(op, ast.Mod):
            if right == 0:
                raise ExpressionError("EXPRESSION_DIV_BY_ZERO", "除数为 0")
            return _guard_value(left % right)
        if isinstance(op, ast.Pow):
            if isinstance(right, (int, float)) and abs(right) > 64:
                raise ExpressionError("EXPRESSION_POW_TOO_LARGE", "幂指数超过 64")
            return _guard_value(left**right)
    except ExpressionError:
        raise
    except (TypeError, ValueError, OverflowError) as exc:
        raise ExpressionError("EXPRESSION_OP_FAILED", f"运算失败：{exc}") from exc
    raise ExpressionError("EXPRESSION_FORBIDDEN_NODE", f"不支持的二元运算 {type(op).__name__}")


def _compare(op: ast.cmpop, left: Any, right: Any) -> bool:
    try:
        if isinstance(op, ast.Eq):
            return bool(left == right)
        if isinstance(op, ast.NotEq):
            return bool(left != right)
        if isinstance(op, ast.Lt):
            return bool(left < right)
        if isinstance(op, ast.LtE):
            return bool(left <= right)
        if isinstance(op, ast.Gt):
            return bool(left > right)
        if isinstance(op, ast.GtE):
            return bool(left >= right)
        if isinstance(op, ast.In):
            return bool(left in right)
        if isinstance(op, ast.NotIn):
            return bool(left not in right)
    except TypeError as exc:
        raise ExpressionError("EXPRESSION_COMPARE_FAILED", f"比较失败：{exc}") from exc
    raise ExpressionError("EXPRESSION_FORBIDDEN_NODE", f"不支持的比较运算 {type(op).__name__}")
