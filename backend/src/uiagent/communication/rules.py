"""通信事件的字段拆分与规则匹配（配方 mode=text-assembly / text-direct）。"""

from __future__ import annotations

from typing import Any

from ..recipe.models import CommunicationReceiveEvent, CommunicationSendEvent

_OPS = {
    "equal": lambda left, right: left == right,
    "not-equal": lambda left, right: left != right,
    "contains": lambda left, right: right in left,
    "starts-with": lambda left, right: left.startswith(right),
    "ends-with": lambda left, right: left.endswith(right),
}


def extract_fields(text: str, event: CommunicationReceiveEvent) -> dict[str, str]:
    """按事件声明拆分字段：全部 length=0 时按分隔符位置拆分，否则按 start/length 截取。"""
    fields = event.fields
    if not fields:
        return {}
    if all(field.length <= 0 for field in fields):
        separator = event.separator or ","
        parts = text.split(separator) if separator else [text]
        return {field.name: (parts[i] if i < len(parts) else "") for i, field in enumerate(fields)}
    out: dict[str, str] = {}
    for field in fields:
        start = max(0, int(field.start))
        length = int(field.length)
        out[field.name] = text[start : start + length] if length > 0 else text[start:]
    return out


def match_event(text: str, event: CommunicationReceiveEvent) -> bool:
    if not event.rules:
        return False
    values = extract_fields(text, event)
    for rule in event.rules:
        actual = values.get(rule.field)
        if actual is None:
            return False
        expected = "" if rule.value is None else str(rule.value)
        op = _OPS.get(rule.op)
        if op is None:
            return False
        if not op(actual.strip(), expected.strip()):
            return False
    return True


def match_events(text: str, events: list[CommunicationReceiveEvent]) -> list[CommunicationReceiveEvent]:
    return [event for event in events if match_event(text, event)]


def build_send_text(event: CommunicationSendEvent, values: dict[str, Any]) -> str:
    separator = event.separator or ","
    parts = [str(values.get(item.name, "")) for item in event.items]
    return separator.join(parts)
