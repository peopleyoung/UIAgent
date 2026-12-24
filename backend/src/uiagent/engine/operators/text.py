import math
import re
from collections.abc import Mapping

from ...state import OperatorResult, RunContext
from ...values import PortValue
from ._base import BaseOperator, _finite, _raw


def _condition_value(value: object, low: float, high: float) -> bool:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("condition value must be numeric")
    if not math.isfinite(float(value)):
        raise ValueError("condition value must be finite")
    return low <= value <= high


class ConditionCheckOperator(BaseOperator):
    operator_id, contract_version = "indusmind.condition-check", 3

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            mode = str(params.get("mode", "all"))
            if mode not in {"all", "any"}:
                raise ValueError("mode must be all or any")
            lines = [line for line in str(params.get("conditions", "integer1,0,0\n")).splitlines() if line.strip()]
            if not lines or len(lines) > 64:
                raise ValueError("conditions must contain 1..64 rows")
            checks: list[bool] = []
            for line in lines:
                if len(line) > 256:
                    raise ValueError("condition row is too long")
                parts = [part.strip() for part in line.split(",")]
                if len(parts) != 3:
                    raise ValueError("condition must be port,min,max")
                low, high = _finite(parts[1], "min"), _finite(parts[2], "max")
                if low > high:
                    raise ValueError("min must be <= max")
                if parts[0] not in inputs:
                    raise ValueError(f"missing input {parts[0]}")
                checks.append(_condition_value(_raw(inputs[parts[0]]), low, high))
            value = all(checks) if mode == "all" else any(checks)
            return {"ok_ng": value, "result": value, "condition_results": checks}

        return self._call(work)


_PLACEHOLDER_START = re.compile(r"<([A-Za-z_]\w*)(?:\(([^()]*)\))?>")
_FORMAT = re.compile(r"%(?P<zero>0)?(?P<width>[0-9]{0,2})(?:\.(?P<precision>[0-9]{0,2}))?(?P<kind>[df])$")


def _decode_literal(text: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(text):
        if text[index] == "\\" and index + 1 < len(text) and text[index + 1] in "rnt\\":
            result.append({"r": "\r", "n": "\n", "t": "\t", "\\": "\\"}[text[index + 1]])
            index += 2
        else:
            result.append(text[index])
            index += 1
    return "".join(result)


def _format_value(value: object, fmt: str | None, element_separator: str = ",") -> str:
    if fmt is None:
        if isinstance(value, bool):
            return "true" if value else "false"
        if isinstance(value, (list, tuple)):
            return element_separator.join(_format_value(item, None, element_separator) for item in value)
        return str(value)
    match = _FORMAT.fullmatch(fmt)
    if not match:
        raise ValueError("invalid printf format")
    width = int(match.group("width") or 0)
    precision_text = match.group("precision")
    precision = 6 if precision_text is None else int(precision_text or 0)
    if width > 32 or precision > 12:
        raise ValueError("printf format exceeds limits")
    kind = match.group("kind")
    if kind == "d":
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError("%d requires integer")
        return f"{value:0{width}d}" if match.group("zero") else f"{value:{width}d}"
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError("%f requires number")
    if not math.isfinite(float(value)):
        raise ValueError("value must be finite")
    return f"{float(value):0{width}.{precision}f}" if match.group("zero") else f"{float(value):{width}.{precision}f}"


class FormatTextOperator(BaseOperator):
    operator_id, contract_version = "indusmind.format-text", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            template = str(params.get("items", "<text1>"))
            array_separator = str(params.get("array_separator", "0"))
            if array_separator not in {"0", "1"}:
                raise ValueError("array_separator must be 0 or 1")
            element_separator = "" if array_separator == "0" else str(params.get("element_separator", ","))
            if len(template) > 8192:
                raise ValueError("template exceeds 8192 characters")
            output: list[str] = []
            output_bytes = 0

            def append_piece(value: str) -> None:
                nonlocal output_bytes
                if len(value) > 65536:
                    raise ValueError("formatted output exceeds 65536 bytes")
                output_bytes += len(value.encode("utf-8"))
                if output_bytes > 65536:
                    raise ValueError("formatted output exceeds 65536 bytes")
                output.append(value)

            index = 0
            while index < len(template):
                if template[index] == "\\":
                    if index + 1 < len(template) and template[index + 1] in "rnt\\":
                        append_piece(_decode_literal(template[index : index + 2]))
                        index += 2
                    else:
                        append_piece(template[index])
                        index += 1
                    continue
                if template[index] != "<":
                    start = index
                    while index < len(template) and template[index] not in "<\\":
                        index += 1
                    append_piece(_decode_literal(template[start:index]))
                    continue
                match = _PLACEHOLDER_START.match(template, index)
                if match is None:
                    raise ValueError("unclosed or invalid placeholder")
                name, fmt = match.groups()
                if name not in inputs:
                    raise ValueError(f"missing input {name}")
                append_piece(_format_value(_raw(inputs[name]), fmt, element_separator))
                index = match.end()
            result = "".join(output)
            if params.get("hex_output", False):
                result = result.encode("utf-8").hex(" ").upper()
            end_type = str(params.get("end_type", "none"))
            suffix = {"none": "", "cr": "\r", "lf": "\n", "crlf": "\r\n"}.get(end_type)
            if suffix is None:
                raise ValueError("invalid end_type")
            if suffix and not result.endswith(suffix):
                result += suffix
            if len(result.encode("utf-8")) > 65536:
                raise ValueError("formatted output exceeds 65536 bytes")
            return {"text": result, "result_text": result}

        return self._call(work)


class StringCompareOperator(BaseOperator):
    operator_id, contract_version = "indusmind.string-compare", 1

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            values = [_raw(value) for key, value in sorted(inputs.items()) if key.startswith(("input", "value")) and value is not None]
            if not values:
                raise ValueError("at least one string input is required")
            if any(not isinstance(value, str) for value in values) or not isinstance(params.get("expected", ""), str):
                raise TypeError("string compare requires strings")
            if any(not value for value in values):
                raise ValueError("string inputs must not be empty")
            expected = str(params.get("expected", ""))
            if len(expected) > 8192:
                raise ValueError("expected exceeds 8192 characters")
            mode = str(params.get("mode", "all-equal"))
            if mode not in {"all-equal", "any-equal"}:
                raise ValueError("invalid comparison mode")
            if params.get("ignore_case", True):
                expected = expected.casefold()
                values = [value.casefold() for value in values if isinstance(value, str)]
            result = all(value == expected for value in values) if mode == "all-equal" else any(value == expected for value in values)
            return {"result": result, "ok_ng": result}

        return self._call(work)


