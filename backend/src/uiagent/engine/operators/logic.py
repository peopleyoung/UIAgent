import ast
import math
import operator
import re
from collections.abc import Callable, Mapping
from typing import ClassVar, cast

from ...state import OperatorResult, RunContext
from ...values import PortValue
from ._base import BaseOperator, _integer, _raw


class CalculationOverflowError(OverflowError):
    code = "CALCULATION_OVERFLOW"


class CalculationError(ZeroDivisionError):
    code = "CALCULATION_ERROR"


class LogicOperationOperator(BaseOperator):
    operator_id, contract_version = "indusmind.logic-operation", 2

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            values = [_raw(value) for value in inputs.values()]
            operation_name = str(params.get("operation", "and"))
            if operation_name not in {"and", "or", "xor", "not"}:
                raise ValueError("invalid logic operation")
            required_count = len(values) == 1 if operation_name == "not" else len(values) >= 2
            if not required_count or any(not isinstance(value, bool) for value in values):
                raise TypeError("logic operation requires typed boolean operands")
            if operation_name == "and":
                value = all(values)
            elif operation_name == "or":
                value = any(values)
            elif operation_name == "xor":
                value = sum(item is True for item in values) % 2 == 1
            else:
                value = not values[0]
            return {"result": bool(value), "ok_ng": bool(value)}

        return self._call(work)


class ValueConvertOperator(BaseOperator):
    operator_id, contract_version = "indusmind.value-convert", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            values = [_raw(value) for value in inputs.values() if value is not None]
            out: int | float | bool | str
            if len(values) != 1:
                raise ValueError("exactly one input is required")
            value = values[0]
            target = str(params.get("target_type", "string"))
            hex_prefix = bool(params.get("hex_prefix", False))
            if hex_prefix and (target != "string" or not isinstance(value, int) or isinstance(value, bool)):
                raise ValueError("hex_prefix is only valid for int to string")
            if target == "int":
                if isinstance(value, bool):
                    out = int(value)
                elif isinstance(value, str):
                    if not re.fullmatch(r"[+-]?[0-9]+", value):
                        raise ValueError("string integer must be decimal")
                    out = int(value, 10)
                elif isinstance(value, (int, float)):
                    if isinstance(value, float) and not math.isfinite(value):
                        raise ValueError("non-finite float")
                    out = int(value)
                else:
                    raise TypeError("cannot convert to int")
                if not -(2**63) <= out <= 2**63 - 1:
                    raise OverflowError("64-bit integer overflow")
            elif target == "float":
                if isinstance(value, bool) or not isinstance(value, (int, float, str)):
                    raise TypeError("cannot convert to float")
                if isinstance(value, str):
                    text = value.strip()
                    if not re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", text):
                        raise ValueError("string float must be a finite decimal")
                    out = float(text)
                else:
                    out = float(value)
                if not math.isfinite(out):
                    raise ValueError("non-finite float")
            elif target == "bool":
                if isinstance(value, bool):
                    out = value
                elif isinstance(value, str) and value.casefold() in {"true", "false", "1", "0"}:
                    out = value.casefold() in {"true", "1"}
                elif isinstance(value, (int, float)) and not isinstance(value, bool) and value in (0, 1):
                    out = bool(value)
                else:
                    raise TypeError("cannot convert to bool")
            elif target == "string":
                if not isinstance(value, (bool, int, float, str)):
                    raise TypeError("string conversion requires a scalar")
                decimals = _integer(params.get("decimals", 6), "decimals")
                if decimals < 0 or decimals > 12:
                    raise ValueError("decimals must be 0..12")
                if isinstance(value, bool):
                    out = "true" if value else "false"
                elif isinstance(value, int) and hex_prefix:
                    out = f"0x{value:x}"
                elif isinstance(value, float):
                    if not math.isfinite(value):
                        raise ValueError("non-finite float")
                    out = f"{value:.{decimals}f}"
                else:
                    out = str(value)
            else:
                raise ValueError("unsupported target_type")
            key = {"int": "out_int", "float": "out_float", "bool": "out_bool", "string": "out_string"}[target]
            return {key: out, "value": out}

        return self._call(work)


class SafeExpression:
    BIN: ClassVar[dict[type[ast.operator], Callable[[object, object], object]]] = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
    CMP: ClassVar[dict[type[ast.cmpop], Callable[[object, object], bool]]] = {
        ast.Gt: cast(Callable[[object, object], bool], operator.gt),
        ast.GtE: cast(Callable[[object, object], bool], operator.ge),
        ast.Lt: cast(Callable[[object, object], bool], operator.lt),
        ast.LtE: cast(Callable[[object, object], bool], operator.le),
        ast.Eq: cast(Callable[[object, object], bool], operator.eq),
        ast.NotEq: cast(Callable[[object, object], bool], operator.ne),
    }

    def __init__(self, names: Mapping[str, object]) -> None:
        self.names = dict(names)
        self.count = 0

    def evaluate(self, source: str) -> object:
        if len(source) > 4096:
            raise ValueError("expression is too long")
        source = re.sub(r"\bif\s*\(", "iif(", source)
        tree = ast.parse(source, mode="eval")
        if sum(1 for _ in ast.walk(tree)) > 256:
            raise ValueError("expression has too many AST nodes")
        return self.node(tree.body, 0)

    def node(self, node: ast.AST, depth: int) -> object:
        if depth > 32:
            raise ValueError("expression is too deep")
        self.count += 1
        if (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.Constant)
            and type(node.operand.value) is int
            and node.operand.value == 2**63
        ):
            return -(2**63)
        if (
            isinstance(node, ast.UnaryOp)
            and isinstance(node.op, ast.USub)
            and isinstance(node.operand, ast.BinOp)
            and isinstance(node.operand.op, ast.Pow)
            and isinstance(node.operand.left, ast.Constant)
            and node.operand.left.value == 2
            and isinstance(node.operand.right, ast.Constant)
            and node.operand.right.value == 63
        ):
            return -(2**63)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool):
                return node.value
            if not isinstance(node.value, (int, float)):
                raise TypeError("only numeric and boolean constants are allowed")
            if isinstance(node.value, int) and not -(2**63) <= node.value <= 2**63 - 1:
                raise CalculationOverflowError("64-bit integer overflow")
            if isinstance(node.value, float) and not math.isfinite(node.value):
                raise ValueError("non-finite constant")
            return node.value
        if isinstance(node, ast.Name):
            if node.id not in self.names:
                raise ValueError(f"unknown variable {node.id}")
            value = self.names[node.id]
            if not isinstance(value, (bool, int, float)):
                raise TypeError("variables must be numeric or boolean")
            if isinstance(value, int) and not isinstance(value, bool) and not -(2**63) <= value <= 2**63 - 1:
                raise CalculationOverflowError("64-bit integer input overflow")
            if isinstance(value, float) and not math.isfinite(value):
                raise ValueError("non-finite variable")
            return value
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            value = self.node(node.operand, depth + 1)
            if isinstance(value, bool):
                raise TypeError("boolean arithmetic is forbidden")
            if not isinstance(value, (int, float)):
                raise TypeError("unary arithmetic requires numeric values")
            result = -value if isinstance(node.op, ast.USub) else +value
            return self._check(result)
        if isinstance(node, ast.BinOp) and type(node.op) in self.BIN:
            left = self.node(node.left, depth + 1)
            right = self.node(node.right, depth + 1)
            if isinstance(left, bool) or isinstance(right, bool):
                raise TypeError("boolean arithmetic is forbidden")
            if isinstance(node.op, ast.Div) and right == 0:
                raise CalculationError("division by zero")
            if isinstance(node.op, ast.Mult) and isinstance(left, int) and isinstance(right, int) and left and right:
                magnitude_limit = 2**63 if (left < 0) != (right < 0) else 2**63 - 1
                if abs(left) > magnitude_limit // abs(right):
                    raise CalculationOverflowError("64-bit multiplication overflow")
            return self._check(self.BIN[type(node.op)](left, right))
        if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in self.CMP:
            left, right = self.node(node.left, depth + 1), self.node(node.comparators[0], depth + 1)
            return self.CMP[type(node.ops[0])](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "iif" and len(node.args) == 3:
            condition = self.node(node.args[0], depth + 1)
            if not isinstance(condition, bool):
                raise TypeError("if condition must be boolean")
            return self.node(node.args[1] if condition else node.args[2], depth + 1)
        raise ValueError("expression syntax is not allowed")

    @staticmethod
    def validate_syntax(source: str, allowed_names: set[str] | None = None) -> None:
        if len(source) > 4096:
            raise ValueError("expression is too long")
        if re.search(r"<[A-Za-z_]\w*(?:$|(?=[^>]))", source):
            raise ValueError("malformed placeholder")
        placeholders = re.findall(r"<([A-Za-z_]\w*)>", source)
        if allowed_names is not None:
            for name in placeholders:
                if name not in allowed_names:
                    raise ValueError(f"undefined placeholder {name}")
        normalized = re.sub(r"<([A-Za-z_]\w*)>", r"\1", source)
        normalized = re.sub(r"\bif\s*\(", "iif(", normalized)
        try:
            tree = ast.parse(normalized, mode="eval")
        except SyntaxError as exc:
            raise ValueError("expression syntax is invalid") from exc
        if sum(1 for _ in ast.walk(tree)) > 256:
            raise ValueError("expression has too many AST nodes")

        def walk(node: ast.AST, depth: int) -> None:
            if depth > 32:
                raise ValueError("expression is too deep")
            if (
                isinstance(node, ast.UnaryOp)
                and isinstance(node.op, ast.USub)
                and isinstance(node.operand, ast.Constant)
                and type(node.operand.value) is int
                and node.operand.value == 2**63
            ):
                return
            if (
                isinstance(node, ast.UnaryOp)
                and isinstance(node.op, ast.USub)
                and isinstance(node.operand, ast.BinOp)
                and isinstance(node.operand.op, ast.Pow)
                and isinstance(node.operand.left, ast.Constant)
                and node.operand.left.value == 2
                and isinstance(node.operand.right, ast.Constant)
                and node.operand.right.value == 63
            ):
                return
            if isinstance(node, ast.Constant):
                if isinstance(node.value, bool):
                    return
                if not isinstance(node.value, (int, float)):
                    raise TypeError("only numeric and boolean constants are allowed")
                if isinstance(node.value, int) and not -(2**63) <= node.value <= 2**63 - 1:
                    raise ValueError("64-bit integer overflow")
                if isinstance(node.value, float) and not math.isfinite(node.value):
                    raise ValueError("non-finite constant")
                return
            if isinstance(node, ast.Name):
                if allowed_names is not None and node.id not in allowed_names:
                    raise ValueError(f"unknown variable {node.id}")
                return
            if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
                walk(node.operand, depth + 1)
                return
            if isinstance(node, ast.BinOp) and type(node.op) in SafeExpression.BIN:
                walk(node.left, depth + 1)
                walk(node.right, depth + 1)
                return
            if isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in SafeExpression.CMP:
                walk(node.left, depth + 1)
                walk(node.comparators[0], depth + 1)
                return
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "iif"
                and len(node.args) == 3
                and not node.keywords
            ):
                for arg in node.args:
                    walk(arg, depth + 1)
                return
            raise ValueError("expression syntax is not allowed")

        walk(tree.body, 0)

    @staticmethod
    def _check(value: object) -> object:
        if isinstance(value, int) and not isinstance(value, bool) and not -(2**63) <= value <= 2**63 - 1:
            raise CalculationOverflowError("64-bit integer overflow")
        if isinstance(value, float) and not math.isfinite(value):
            raise CalculationOverflowError("non-finite result")
        return value


class VariableCalculationOperator(BaseOperator):
    operator_id, contract_version = "indusmind.variable-calculation", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            expression = str(params.get("expression", "0"))
            out: object
            names: dict[str, object] = {}
            for key, raw_value in inputs.items():
                value = _raw(raw_value)
                if not isinstance(value, (bool, int, float)):
                    raise TypeError("calculation input must be numeric or boolean")
                names[key] = value
                expression = re.sub(rf"<{re.escape(key)}>", key, expression)
            if re.search(r"<[A-Za-z_]\w*(?:$|(?=[^>]))", expression):
                raise ValueError("malformed placeholder")
            if re.search(r"<[A-Za-z_]\w*>", expression):
                raise ValueError("undefined placeholder")
            out = SafeExpression(names).evaluate(expression)
            output_type = str(params.get("output_type", "int"))
            if output_type == "int":
                if isinstance(out, bool) or not isinstance(out, int):
                    raise TypeError("output_type int requires integer result")
                if not -(2**63) <= out <= 2**63 - 1:
                    raise CalculationOverflowError("64-bit integer overflow")
                key = "out_int"
            elif output_type == "float":
                if isinstance(out, bool) or not isinstance(out, (int, float)) or not math.isfinite(float(out)):
                    raise TypeError("output_type float requires finite number")
                out = float(out)
                key = "out_float"
            elif output_type == "bool":
                if not isinstance(out, bool):
                    raise TypeError("output_type bool requires boolean result")
                key = "out_bool"
            else:
                raise ValueError("invalid output_type")
            return {key: out, "value": out}

        return self._call(work)


