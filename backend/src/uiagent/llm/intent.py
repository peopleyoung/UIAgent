"""意图/操作驱动的看板编排编译器。

模型只输出紧凑意图 JSON（``{"reply": ..., "ops": [...]}`` 或全量
``{"reply": ..., "replace": true, "widgets": [...]}``），这里确定性地解析成完整
BoardDocument：流程/节点/端口解析、卡片构造、自动排版、匹配增删改，最后统一过
:func:`validate_board_document`。

硬约束：
- 解析不到流程/节点/端口/全局变量时**跳过该 widget 并在 reply 里说明**，绝不编造
  ``nodeId`` / ``portId`` / 绑定路径。
- 非全量替换模式下，未被 ``match`` 命中的卡片逐字段保持原样（id / 标题 / props /
  绑定 / layout 全部不变），模型不重抄它们。
- 排版由后端算：新增卡片在 12 列网格上找不重叠空位；改布局产生重叠时保持用户指定
  的目标卡优先，其余受影响卡片确定性重排。
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any

from ..a2ui.board import pack_layouts, validate_board_document
from ..a2ui.catalog import _json_candidates
from ..a2ui.protocol import binding, board_document
from .rules import (
    GRID_COLUMNS,
    PORT_KEYS,
    PORT_PREFERENCE,
    _binding_paths,
    _card,
    _card_title,
    _occupied,
    _ports,
    _sanitize_id,
    _split,
    _unique_id,
    card_diff,
)

MAX_WIDGETS = 24
MAX_OPS = 24
SLOT_MAX_ROWS = 200
_CN_DIGITS = {
    "零": 0,
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

DIRECTION_LABELS = {"inputs": "输入", "outputs": "输出", "intermediates": "中间产物"}
DEFAULT_DIRECTIONS = ("outputs", "intermediates", "inputs")
ACTION_WHITELIST = ("flow.run", "stats.reset", "param.reset")

KIND_ALIASES: dict[str, str] = {
    "image": "image",
    "visionimage": "image",
    "图像": "image",
    "图片": "image",
    "画面": "image",
    "okng": "okNg",
    "ok_ng": "okNg",
    "ok-ng": "okNg",
    "lamp": "okNg",
    "判定": "okNg",
    "判定灯": "okNg",
    "regions": "regions",
    "regiontable": "regions",
    "区域": "regions",
    "区域表": "regions",
    "metric": "metric",
    "kpi": "metric",
    "kpivalue": "metric",
    "指标": "metric",
    "指标卡": "metric",
    "text": "text",
    "textvalue": "text",
    "文本": "text",
    "json": "json",
    "jsonvalue": "json",
    "trend": "trend",
    "trendchart": "trend",
    "趋势": "trend",
    "趋势图": "trend",
    "button": "button",
    "actionbutton": "button",
    "按钮": "button",
    "queue": "queue",
    "队列": "queue",
    "tcp": "tcp",
    "通信": "tcp",
    "stats": "stats",
    "统计": "stats",
}

KIND_VALUE_TYPES: dict[str, tuple[str, ...]] = {
    "image": ("image", "gray_image"),
    "okNg": ("boolean",),
    "regions": ("regions",),
    "metric": ("number", "integer", "regions"),
    "text": ("string",),
    "json": ("json",),
}

RULES_KIND: dict[str, str] = {
    "image": "image",
    "okNg": "verdict",
    "regions": "regions",
    "metric": "kpi",
    "text": "text",
    "json": "json",
}

KIND_BY_COMPONENT: dict[str, str] = {
    "VisionImage": "image",
    "OkNgLamp": "okNg",
    "RegionTable": "regions",
    "KpiValue": "metric",
    "TextValue": "text",
    "JsonValue": "json",
    "TrendChart": "trend",
    "ActionButton": "button",
}

INTENT_SIZES: dict[str, tuple[int, int]] = {
    "image": (4, 4),
    "okNg": (3, 2),
    "metric": (3, 2),
    "regions": (6, 4),
    "text": (6, 4),
    "json": (6, 4),
    "trend": (6, 3),
    "button": (3, 2),
    "queue": (6, 4),
    "tcp": (6, 4),
    "stats": (3, 2),
}

KIND_BY_VALUE_TYPE: dict[str, str] = {
    "image": "image",
    "gray_image": "image",
    "regions": "regions",
    "boolean": "okNg",
    "number": "metric",
    "integer": "metric",
    "string": "text",
    "json": "json",
}

_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_INTENT_KEYS = ("ops", "widgets", "reply", "replace")
_NODE_PATH = re.compile(r"^/live/nodes/([^/]+)/(inputs|outputs|intermediates)/([^/]+)")
_TREND_PATH = re.compile(r"^/live/trends/(duration|verdict):(.+)$")


class IntentError(Exception):
    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


# ------------------------------------------------------------------ 文本工具


def _norm(value: Any) -> str:
    """比较用的规范化：去空白、小写、中文数字转阿拉伯数字、去掉尾随「号」。"""
    text = re.sub(r"\s+", "", str(value if value is not None else "")).lower()
    text = "".join(str(_CN_DIGITS[char]) if char in _CN_DIGITS else char for char in text)
    return re.sub(r"(?<=\d)号$", "", text)


def _clean_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:120]


def _as_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ 意图解析


def parse_intent_text(text: str) -> dict[str, Any]:
    """从模型输出里稳健提取意图 JSON 对象。

    容忍 ```json 围栏、裸 JSON、夹少量散文与前置非 JSON 片段：逐个候选片段尝试，
    只接受带 ``ops`` / ``widgets`` / ``reply`` / ``replace`` 之一的对象。
    """
    body = _THINK.sub(" ", text or "")
    for candidate in _json_candidates(body):
        try:
            value = json.loads(candidate)
        except ValueError:
            continue
        if isinstance(value, dict) and any(key in value for key in _INTENT_KEYS):
            return value
    raise IntentError("INTENT_PARSE_FAILED", "模型输出里没有可用的意图 JSON 对象", {"text": (text or "")[:400]})


# ------------------------------------------------------------------ 清单索引


def _flow_keys(flow: dict[str, Any]) -> list[str]:
    return [str(flow.get("name") or ""), str(flow.get("id") or "")]


def _node_keys(node: dict[str, Any]) -> list[str]:
    display = str(node.get("displayName") or "")
    keys = [display, str(node.get("id") or "")]
    base = re.sub(r"\s*\d+\s*$", "", display)
    if base and base != display:
        keys.append(base)
    return [key for key in keys if key]


def _manifest_flows(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    return [flow for flow in (manifest.get("flows") or []) if isinstance(flow, dict)]


def _node_index(manifest: dict[str, Any]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    index: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for flow in _manifest_flows(manifest):
        for node in flow.get("nodes", []) or []:
            if isinstance(node, dict) and node.get("id"):
                index[str(node["id"])] = (flow, node)
    return index


def _global_names(manifest: dict[str, Any]) -> set[str]:
    names = {
        str(item["name"]) for item in (manifest.get("globals") or []) if isinstance(item, dict) and item.get("name")
    }
    for flow in _manifest_flows(manifest):
        for node in flow.get("nodes", []) or []:
            if not isinstance(node, dict):
                continue
            for param in node.get("params", []) or []:
                if not isinstance(param, dict) or str(param.get("key") or "") not in ("name", "global_variable"):
                    continue
                value = param.get("value")
                if isinstance(value, str) and value.strip():
                    names.add(value.strip())
    return names


def _queue_index(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        str(item["id"]): item for item in (manifest.get("queues") or []) if isinstance(item, dict) and item.get("id")
    }


def resolve_flows(manifest: dict[str, Any], ref: Any) -> list[dict[str, Any]]:
    flows = _manifest_flows(manifest)
    if not ref:
        return flows
    needle = _norm(ref)
    if not needle:
        return flows
    exact = [flow for flow in flows if any(_norm(key) == needle for key in _flow_keys(flow))]
    if exact:
        return exact
    return [
        flow for flow in flows if any(needle in _norm(key) or _norm(key) in needle for key in _flow_keys(flow) if key)
    ]


def resolve_nodes(
    manifest: dict[str, Any], flow_ref: Any, node_ref: Any
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """按 id / 显示名 / 去空格 / 中文数字等价解析节点；指定流程时只在该流程内找。"""
    if not node_ref:
        return []
    needle = _norm(node_ref)
    if not needle:
        return []
    flows = resolve_flows(manifest, flow_ref) if flow_ref else _manifest_flows(manifest)
    exact: list[tuple[dict[str, Any], dict[str, Any]]] = []
    partial: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for flow in flows:
        for node in flow.get("nodes", []) or []:
            if not isinstance(node, dict) or not node.get("id"):
                continue
            keys = [_norm(key) for key in _node_keys(node)]
            if any(key == needle for key in keys):
                exact.append((flow, node))
            elif any(needle in key or key in needle for key in keys):
                partial.append((flow, node))
    return exact or partial


def resolve_port(
    node: dict[str, Any], kind: str | None, direction: Any, port_ref: Any
) -> tuple[str, dict[str, Any]] | None:
    """解析端口：显式 port（id 或 label）优先，否则按 kind 的类型偏好自动挑。"""
    directions = [str(direction)] if str(direction or "") in PORT_KEYS else list(DEFAULT_DIRECTIONS)
    ports = {key: _ports(node, key) for key in directions}
    if port_ref:
        needle = _norm(port_ref)
        for key in directions:
            for port in ports[key]:
                if _norm(port.get("id")) == needle or _norm(port.get("label")) == needle:
                    return key, port
        for key in directions:
            for port in ports[key]:
                if needle in _norm(port.get("id")) or needle in _norm(port.get("label")):
                    return key, port
        return None
    wanted = KIND_VALUE_TYPES.get(kind or "", ())
    if wanted:
        for key in directions:
            for port in ports[key]:
                if port.get("valueType") in wanted:
                    return key, port
        return None
    for value_type in PORT_PREFERENCE:
        for key in directions:
            for port in ports[key]:
                if port.get("valueType") == value_type:
                    return key, port
    return None


def _kind_of(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    return KIND_ALIASES.get(_norm(value))


# ------------------------------------------------------------------ widget 编译


def _global_card(name: str, manifest: dict[str, Any], title: str) -> dict[str, Any]:
    item = next(
        (entry for entry in (manifest.get("globals") or []) if isinstance(entry, dict) and entry.get("name") == name),
        {},
    )
    tone = {"ProductNG": "bad", "ProductOK": "good", "ProductRate": "good"}.get(name, "neutral")
    card: dict[str, Any] = {
        "component": "KpiValue",
        "label": title or name,
        "value": binding(f"/live/globals/{name}"),
        "unit": "%" if name.endswith("Rate") else "件",
        "tone": tone,
    }
    comment = item.get("comment")
    if isinstance(comment, str) and comment:
        card["subtext"] = comment
    return card


def _trend_card(flow: dict[str, Any], metric: str, title: str) -> dict[str, Any]:
    key = "duration" if metric == "duration" else "verdict"
    label = title or (
        f"{flow.get('name') or '流程'} " + ("耗时趋势" if key == "duration" else "判定趋势（1=OK，0=NG，-1=异常）")
    )
    return {
        "component": "TrendChart",
        "label": label,
        "values": binding(f"/live/trends/{key}:{flow['id']}"),
        "maxPoints": 60,
        "unit": "ms" if key == "duration" else "",
    }


def _button_card(
    spec: dict[str, Any], manifest: dict[str, Any], title: str
) -> tuple[dict[str, Any] | None, str | None]:
    action = str(spec.get("action") or spec.get("event") or "flow.run").strip()
    if action not in ACTION_WHITELIST:
        return None, f"不支持的动作按钮事件：{action}"
    context: dict[str, Any] = {}
    label = title
    if action == "flow.run":
        flows = resolve_flows(manifest, spec.get("flow"))
        if spec.get("flow") and not flows:
            return None, f"找不到流程：{spec.get('flow')}"
        flow = flows[0] if flows else None
        context = {"flowId": str(flow["id"]) if flow else ""}
        label = label or (f"运行{flow.get('name')}" if flow else "运行全部流程")
    elif action == "param.reset":
        nodes = resolve_nodes(manifest, spec.get("flow"), spec.get("node"))
        if not nodes:
            return None, "param.reset 按钮必须绑定一个真实节点"
        flow, node = nodes[0]
        context = {"nodeId": str(node["id"])}
        label = label or f"重置{flow.get('name') or ''}{node.get('displayName') or node['id']}参数"
    else:
        label = label or "统计清零"
    card: dict[str, Any] = {"component": "ActionButton", "label": label}
    card["action"] = {"event": {"name": action, "context": context}}
    return card, None


def compile_widget(spec: Any, manifest: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
    """把语义 widget 描述编译成卡片属性（不含 id / layout）。

    返回 ``(card, None)`` 或 ``(None, 失败原因)``——失败时绝不编造绑定。
    """
    if not isinstance(spec, dict):
        return None, "widget 描述不是对象"
    kind = _kind_of(spec.get("kind") or spec.get("type"))
    title = _clean_text(spec.get("title") or spec.get("label"))
    raw_kind = str(spec.get("kind") or spec.get("type") or "").strip()
    if kind is None and raw_kind:
        return None, f"未知的 widget 类型：{raw_kind}"

    if kind == "trend":
        flows = resolve_flows(manifest, spec.get("flow"))
        if not flows:
            return None, f"找不到流程：{spec.get('flow') or '（未指定）'}"
        metric = _norm(spec.get("metric") or "verdict")
        return _trend_card(flows[0], "duration" if metric in ("duration", "耗时") else "verdict", title), None

    if kind == "tcp":
        return {
            "component": "JsonValue",
            "label": title or "TCP 通信状态",
            "value": binding("/live/communication"),
        }, None

    if kind == "stats":
        return {
            "component": "KpiValue",
            "label": title or "累计运行次数",
            "value": binding("/live/stats/runsTotal"),
            "unit": "次",
            "tone": "neutral",
        }, None

    if kind == "queue":
        queues = [item for item in (manifest.get("queues") or []) if isinstance(item, dict) and item.get("id")]
        ref = spec.get("queue")
        if ref:
            needle = _norm(ref)
            queues = [item for item in queues if _norm(item.get("id")) == needle or _norm(item.get("name")) == needle]
            if not queues:
                return None, f"找不到数据队列：{ref}"
        if not queues:
            return None, "当前方案没有可用的数据队列"
        target = queues[0]
        return {
            "component": "JsonValue",
            "label": title or f"队列 {target.get('name') or target['id']}",
            "value": binding(f"/live/queues/{target['id']}"),
        }, None

    if kind == "button":
        return _button_card(spec, manifest, title)

    if kind == "metric" and (spec.get("global") or spec.get("name")):
        name = str(spec.get("global") or spec.get("name")).strip()
        if name not in _global_names(manifest):
            return None, f"全局变量不存在：{name}"
        return _global_card(name, manifest, title), None

    node_ref = spec.get("node")
    if not node_ref:
        return None, f"widget 缺少 node（kind={raw_kind or '自动'}）"
    candidates = resolve_nodes(manifest, spec.get("flow"), node_ref)
    if not candidates:
        scope = f"{spec.get('flow')} / " if spec.get("flow") else ""
        return None, f"找不到节点：{scope}{node_ref}"
    flow, node = candidates[0]
    picked = resolve_port(node, kind, spec.get("direction"), spec.get("port"))
    if picked is None:
        wanted = "、".join(KIND_VALUE_TYPES.get(kind or "", ())) or "任意"
        return None, f"节点「{node.get('displayName') or node['id']}」没有匹配端口（需要 {wanted}）"
    direction, port = picked
    value_type = str(port.get("valueType") or "")
    if kind is None:
        kind = KIND_BY_VALUE_TYPE.get(value_type)
        if kind is None:
            return None, f"端口 {port['id']} 的类型 {value_type or '未知'} 没有对应组件"
    wanted_types = KIND_VALUE_TYPES.get(kind, ())
    if wanted_types and value_type not in wanted_types:
        return None, f"端口 {port['id']}（{value_type or '未知'}）不能用作 {kind} 卡片"
    rules_kind = RULES_KIND[kind]
    if kind == "metric" and value_type == "regions":
        rules_kind = "regions_count"
    card = dict(_card(node, flow, direction, port, rules_kind))
    if title:
        if "title" in card:
            card["title"] = title
        elif "label" in card:
            card["label"] = title
    return card, None


def _size_for(kind: str | None, component: str, spec: Any) -> tuple[int, int]:
    default = INTENT_SIZES.get(kind or "", (4, 2))
    width, height = default
    if isinstance(spec, dict):
        raw_w = _as_int(spec.get("w"))
        raw_h = _as_int(spec.get("h"))
        if raw_w is not None:
            width = raw_w
        if raw_h is not None:
            height = raw_h
    width = max(1, min(GRID_COLUMNS, width))
    height = max(1, min(24, height))
    if not component:
        return width, height
    return width, height


def _kind_of_built(spec: Any, built: dict[str, Any]) -> str | None:
    """优先用模型声明的 kind，缺失时按编译出的组件类型回推，保证默认尺寸合理。"""
    if isinstance(spec, dict):
        kind = _kind_of(spec.get("kind") or spec.get("type"))
        if kind:
            return kind
    return KIND_BY_COMPONENT.get(str(built.get("component") or "")) or None


# ------------------------------------------------------------------ 卡片信息与匹配


def _ordered_cards(root: dict[str, Any], cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = [str(child) for child in root.get("children", []) if isinstance(child, str)]
    return sorted(
        cards,
        key=lambda card: order.index(str(card.get("id"))) if str(card.get("id")) in order else len(order),
    )


def _card_node_id(card: dict[str, Any]) -> str | None:
    for path in _binding_paths(card):
        match = _NODE_PATH.match(path)
        if match:
            return match.group(1)
    return None


def _card_flow_id(card: dict[str, Any], nodes: dict[str, tuple[dict[str, Any], dict[str, Any]]]) -> str | None:
    node_id = _card_node_id(card)
    if node_id and node_id in nodes:
        return str(nodes[node_id][0].get("id") or "") or None
    for path in _binding_paths(card):
        match = _TREND_PATH.match(path)
        if match:
            return match.group(2)
    return None


def card_infos(cards: list[dict[str, Any]], manifest: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = _node_index(manifest)
    infos: list[dict[str, Any]] = []
    for index, card in enumerate(cards, start=1):
        node_id = _card_node_id(card)
        flow, node = nodes.get(node_id or "", ({}, {}))
        infos.append(
            {
                "index": index,
                "id": str(card.get("id")),
                "component": str(card.get("component") or ""),
                "kind": KIND_BY_COMPONENT.get(str(card.get("component") or ""), ""),
                "title": _card_title(card),
                "node_id": node_id,
                "node_name": str(node.get("displayName") or "") if node else "",
                "flow_id": _card_flow_id(card, nodes),
                "flow_name": str(flow.get("name") or "") if flow else "",
                "card": card,
            }
        )
    return infos


def _match_cards(infos: list[dict[str, Any]], match: Any, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(match, dict):
        return []
    criteria = {key: value for key, value in match.items() if value not in (None, "", [], {})}
    if not criteria:
        return []
    flow_ids: set[str] | None = None
    if criteria.get("flow"):
        resolved = resolve_flows(manifest, criteria["flow"])
        if not resolved:
            return []
        flow_ids = {str(flow.get("id") or "") for flow in resolved}
    node_ids: set[str] | None = None
    if criteria.get("node"):
        resolved_nodes = resolve_nodes(manifest, criteria.get("flow"), criteria["node"])
        if not resolved_nodes:
            return []
        node_ids = {str(node["id"]) for _, node in resolved_nodes}
    kinds: set[str] | None = None
    if criteria.get("kind") or criteria.get("type"):
        kind = _kind_of(criteria.get("kind") or criteria.get("type"))
        if kind is None:
            return []
        kinds = {kind}
    components: set[str] | None = None
    if criteria.get("component"):
        components = {str(criteria["component"])}
    ids: set[str] | None = None
    if criteria.get("ids") or criteria.get("id"):
        raw = criteria.get("ids") if criteria.get("ids") is not None else criteria.get("id")
        values = raw if isinstance(raw, list) else [raw]
        ids = {_norm(item) for item in values if isinstance(item, (str, int))}
        if not ids:
            return []
    title = _norm(criteria["title"]) if criteria.get("title") else None
    index = _as_int(criteria["index"]) if criteria.get("index") is not None else None

    selected: list[dict[str, Any]] = []
    for info in infos:
        if criteria.get("all") is False:
            continue
        if index is not None:
            position = index if index > 0 else len(infos) + index + 1
            if info["index"] != position:
                continue
        if ids is not None and _norm(info["id"]) not in ids:
            continue
        if title is not None and title not in _norm(info["title"]):
            continue
        if flow_ids is not None and (info["flow_id"] or "") not in flow_ids:
            continue
        if node_ids is not None and (info["node_id"] or "") not in node_ids:
            continue
        if kinds is not None and info["kind"] not in kinds:
            continue
        if components is not None and info["component"] not in components:
            continue
        selected.append(info)
    return selected


def _describe_match(match: Any) -> str:
    if not isinstance(match, dict):
        return "（未给出匹配条件）"
    parts: list[str] = []
    for key in ("index", "ids", "id", "title", "flow", "node", "kind", "type", "component"):
        if match.get(key) not in (None, "", [], {}):
            parts.append(f"{key}={match[key]}")
    return "、".join(parts) or "（未给出匹配条件）"


def _not_found_note(match: Any, infos: list[dict[str, Any]]) -> str:
    available = "、".join(f"{info['index']}.{info['title']}" for info in infos[:12]) or "（画布为空）"
    return f"没有找到匹配 {_describe_match(match)} 的卡片，当前可选：{available}"


# ------------------------------------------------------------------ 排版


def _layouts_of(cards: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    layouts: dict[str, dict[str, int]] = {}
    for card in cards:
        layout = card.get("layout")
        if isinstance(layout, dict) and all(key in layout for key in ("x", "y", "w", "h")):
            layouts[str(card.get("id"))] = {key: int(layout[key]) for key in ("x", "y", "w", "h")}
    return layouts


def _fits(cells: set[tuple[int, int]], layout: dict[str, int]) -> bool:
    return all(
        (layout["x"] + dx, layout["y"] + dy) not in cells for dx in range(layout["w"]) for dy in range(layout["h"])
    )


def _find_free_slot(cells: set[tuple[int, int]], width: int, height: int, start_y: int = 0) -> dict[str, int] | None:
    for y in range(max(0, start_y), SLOT_MAX_ROWS):
        for x in range(0, GRID_COLUMNS - width + 1):
            candidate = {"x": x, "y": y, "w": width, "h": height}
            if _fits(cells, candidate):
                return candidate
    return None


def _overlapping(layouts: dict[str, dict[str, int]]) -> bool:
    items = list(layouts.items())
    for i in range(len(items)):
        _, a = items[i]
        for j in range(i + 1, len(items)):
            _, b = items[j]
            overlap_x = a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            overlap_y = a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]
            if overlap_x and overlap_y:
                return True
    return False


def _clamp_layout(layout: dict[str, Any]) -> dict[str, int]:
    width = max(1, min(GRID_COLUMNS, int(layout.get("w", 4))))
    height = max(1, min(24, int(layout.get("h", 2))))
    x = max(0, min(GRID_COLUMNS - width, int(layout.get("x", 0))))
    y = max(0, int(layout.get("y", 0)))
    return {"x": x, "y": y, "w": width, "h": height}


def _place_new(
    cards: list[dict[str, Any]], size: tuple[int, int], position: Any, target_ref: Any, manifest: dict[str, Any]
) -> dict[str, int]:
    width, height = size
    layouts = _layouts_of(cards)
    cells = _occupied(layouts)
    pos = _norm(position)
    target = None
    if target_ref:
        matched = _match_cards(card_infos(cards, manifest), {"title": target_ref}, manifest)
        if not matched:
            matched = _match_cards(card_infos(cards, manifest), {"ids": [target_ref]}, manifest)
        target = matched[0]["card"] if matched else None
    if pos in ("left", "right", "beside", "next", "旁边", "并排") and target is not None:
        layout = layouts.get(str(target.get("id")))
        if layout:
            x = layout["x"] - width if pos == "left" else layout["x"] + layout["w"]
            candidate = {"x": x, "y": layout["y"], "w": width, "h": height}
            if 0 <= x and x + width <= GRID_COLUMNS and _fits(cells, candidate):
                return candidate
    if pos in ("bottom", "最下面", "底部"):
        bottom = max((item["y"] + item["h"] for item in layouts.values()), default=0)
        slot = _find_free_slot(cells, width, height, bottom)
        if slot is not None:
            return slot
    slot = _find_free_slot(cells, width, height)
    if slot is not None:
        return slot
    bottom = max((item["y"] + item["h"] for item in layouts.values()), default=0)
    return {"x": 0, "y": bottom, "w": width, "h": height}


def _resolve_overlaps(cards: list[dict[str, Any]], pinned: set[str]) -> list[dict[str, Any]]:
    """改布局后若出现重叠：目标卡位置优先，其余受影响卡片按视觉顺序找空位重排。"""
    layouts = _layouts_of(cards)
    if not _overlapping(layouts):
        return cards
    fixed = {card_id: layouts[card_id] for card_id in pinned if card_id in layouts}
    cells = _occupied(fixed)
    placed: list[dict[str, Any]] = []
    ok = True
    for card in cards:
        card_id = str(card.get("id"))
        if card_id in fixed:
            placed.append(card)
            continue
        current = layouts.get(card_id)
        if current is None:
            slot = _find_free_slot(cells, 4, 2)
            if slot is None:
                ok = False
                placed.append(card)
                continue
            card = {**card, "layout": slot}
            cells |= _occupied({card_id: slot})
            placed.append(card)
            continue
        if _fits(cells, current):
            cells |= _occupied({card_id: current})
            placed.append(card)
            continue
        slot = _find_free_slot(cells, current["w"], current["h"])
        if slot is None:
            ok = False
            placed.append(card)
            continue
        card = {**card, "layout": slot}
        cells |= _occupied({card_id: slot})
        placed.append(card)
    if ok and not _overlapping(_layouts_of(placed)):
        return placed
    return _repack(placed)


def _repack(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """全板确定性紧凑重排：按视觉顺序货架式排布，保留每张卡片的宽高。"""
    ordered = sorted(
        enumerate(cards),
        key=lambda item: (
            int((item[1].get("layout") or {}).get("y", 0)),
            int((item[1].get("layout") or {}).get("x", 0)),
            item[0],
        ),
    )
    sizes: list[tuple[int, int]] = []
    for _, card in ordered:
        raw_layout = card.get("layout")
        layout: dict[str, Any] = raw_layout if isinstance(raw_layout, dict) else {}
        sizes.append(
            (
                max(1, min(GRID_COLUMNS, int(layout.get("w", 4)))),
                max(1, min(24, int(layout.get("h", 2)))),
            )
        )
    layouts = pack_layouts(sizes)
    by_id = {str(card.get("id")): layout for (_, card), layout in zip(ordered, layouts, strict=True)}
    return [{**card, "layout": by_id[str(card.get("id"))]} for card in cards]


# ------------------------------------------------------------------ 文档组装


def _empty_board() -> dict[str, Any]:
    root = {"id": "root", "component": "BoardGrid", "columns": GRID_COLUMNS, "rowHeight": 96, "children": []}
    return board_document([root], title="UIAgent 看板", note="AI 意图编排")


def _document_from(base: dict[str, Any], root: dict[str, Any], cards: list[dict[str, Any]]) -> dict[str, Any]:
    document = board_document(
        [root, *cards],
        title=str(base.get("title") or "UIAgent 看板"),
        note=str(base.get("note") or "AI 意图编排"),
    )
    for key in ("formatVersion", "protocolVersion", "catalogId", "surfaceId", "createdAt"):
        if base.get(key) is not None:
            document[key] = base[key]
    return document


def _new_card_id(card: dict[str, Any], taken: set[str]) -> str:
    component = str(card.get("component") or "card").lower()
    base = component
    for path in _binding_paths(card):
        match = _NODE_PATH.match(path)
        if match:
            base = f"{component}_{match.group(1).replace('-', '')}_{match.group(3)}"
            break
        segments = [item for item in path.split("/") if item]
        if len(segments) >= 3:
            base = f"{component}_{segments[2]}"
            break
    return _unique_id(_sanitize_id(base), taken)


# ------------------------------------------------------------------ ops 执行


def _apply_update(
    card: dict[str, Any], set_spec: dict[str, Any], manifest: dict[str, Any], notes: list[str]
) -> dict[str, Any]:
    updated = dict(card)
    widget = set_spec.get("widget")
    if isinstance(widget, dict):
        built, error = compile_widget(widget, manifest)
        if built is None:
            notes.append(error or "widget 编译失败")
        else:
            updated = dict(built)
            updated["id"] = card.get("id")
            updated["layout"] = card.get("layout")
    title = _clean_text(set_spec.get("title") or set_spec.get("label"))
    if title:
        if "title" in updated:
            updated["title"] = title
        else:
            updated["label"] = title
    layout_spec = set_spec.get("layout")
    if isinstance(layout_spec, dict):
        merged = dict(updated.get("layout") or {})
        for key in ("x", "y", "w", "h"):
            value = _as_int(layout_spec.get(key))
            if value is not None:
                merged[key] = value
        if all(key in merged for key in ("x", "y", "w", "h")):
            updated["layout"] = _clamp_layout(merged)
    return updated


def _position_layout(layout: Any, position: Any, cards: list[dict[str, Any]], card_id: str) -> dict[str, int] | None:
    if not isinstance(layout, dict) or not all(key in layout for key in ("x", "y", "w", "h")):
        return None
    current = _clamp_layout(layout)
    pos = _norm(position)
    others = [item for item in _layouts_of(cards).items() if item[0] != card_id]
    if pos in ("top", "最上", "最上面", "顶部"):
        return {**current, "y": 0}
    if pos in ("bottom", "最下", "最下面", "底部"):
        bottom = max((item["y"] + item["h"] for _, item in others), default=0)
        return {**current, "y": bottom}
    if pos in ("left", "最左", "最左边"):
        return {**current, "x": 0}
    if pos in ("right", "最右", "最右边"):
        return {**current, "x": GRID_COLUMNS - current["w"]}
    return None


def _execute_ops(
    cards: list[dict[str, Any]], ops: list[Any], manifest: dict[str, Any], notes: list[str]
) -> list[dict[str, Any]]:
    state = [copy.deepcopy(card) for card in cards]
    for index, raw in enumerate(ops[:MAX_OPS], start=1):
        if not isinstance(raw, dict):
            notes.append(f"第 {index} 条操作不是对象，已跳过")
            continue
        name = _norm(raw.get("op"))
        if name in ("clear", "清空"):
            state = []
            continue
        if name in ("add", "新增", "添加"):
            spec = raw.get("widget")
            built, error = compile_widget(spec, manifest)
            if built is None:
                notes.append(error or "widget 编译失败")
                continue
            kind = _kind_of_built(spec, built)
            size = _size_for(kind, str(built.get("component") or ""), spec)
            card = dict(built)
            card["id"] = _new_card_id(card, {str(item.get("id")) for item in state})
            card["layout"] = _place_new(state, size, raw.get("position"), raw.get("target"), manifest)
            state.append(card)
            continue
        if name in ("remove", "delete", "删除", "删掉"):
            infos = card_infos(state, manifest)
            matched = _match_cards(infos, raw.get("match"), manifest)
            if not matched:
                notes.append(_not_found_note(raw.get("match"), infos))
                continue
            removed = {info["id"] for info in matched}
            state = [card for card in state if str(card.get("id")) not in removed]
            continue
        if name in ("update", "modify", "修改", "更新"):
            infos = card_infos(state, manifest)
            matched = _match_cards(infos, raw.get("match"), manifest)
            if not matched:
                notes.append(_not_found_note(raw.get("match"), infos))
                continue
            raw_set = raw.get("set")
            set_spec: dict[str, Any] = raw_set if isinstance(raw_set, dict) else {}
            pinned: set[str] = set()
            by_id = {info["id"]: info["card"] for info in matched}
            for card_id, original in by_id.items():
                updated = _apply_update(original, set_spec, manifest, notes)
                positioned = _position_layout(updated.get("layout"), set_spec.get("position"), state, card_id)
                if positioned is not None:
                    updated["layout"] = positioned
                state = [updated if str(card.get("id")) == card_id else card for card in state]
                pinned.add(card_id)
            state = _resolve_overlaps(state, pinned)
            continue
        if name in ("replace", "swap", "替换", "换成"):
            infos = card_infos(state, manifest)
            matched = _match_cards(infos, raw.get("match"), manifest)
            if not matched:
                notes.append(_not_found_note(raw.get("match"), infos))
                continue
            built, error = compile_widget(raw.get("widget"), manifest)
            if built is None:
                notes.append(error or "widget 编译失败")
                continue
            targets = {info["id"] for info in matched}
            state = [
                {**built, "id": str(card.get("id")), "layout": card.get("layout")}
                if str(card.get("id")) in targets
                else card
                for card in state
            ]
            continue
        notes.append(f"不支持的操作：{raw.get('op') or '（空）'}")
    return state


def _compile_widgets(widgets: Any, manifest: dict[str, Any], notes: list[str]) -> list[dict[str, Any]]:
    if not isinstance(widgets, list):
        raise IntentError(
            "INTENT_WIDGETS_INVALID",
            "replace 模式需要 widgets 数组",
            {"widgets": type(widgets).__name__},
        )
    cards: list[dict[str, Any]] = []
    taken: set[str] = set()
    sizes: list[tuple[int, int]] = []
    for spec in widgets[:MAX_WIDGETS]:
        built, error = compile_widget(spec, manifest)
        if built is None:
            notes.append(error or "widget 编译失败")
            continue
        kind = _kind_of_built(spec, built)
        card = dict(built)
        card["id"] = _new_card_id(card, taken)
        taken.add(str(card["id"]))
        cards.append(card)
        sizes.append(_size_for(kind, str(card.get("component") or ""), spec))
    for card, layout in zip(cards, pack_layouts(sizes), strict=True):
        card["layout"] = layout
    return cards


def compile_intent(intent: dict[str, Any], manifest: dict[str, Any], board: dict[str, Any] | None) -> dict[str, Any]:
    """把意图 JSON 编译成通过校验的完整看板文档。

    ``appliedCount == 0`` 时原样返回传入的 ``board``（``unchanged=True``），
    存储层据此不写库、不压撤销栈。
    """
    if not isinstance(intent, dict):
        raise IntentError("INTENT_INVALID", "意图必须是 JSON 对象", {})
    base = board if isinstance(board, dict) and board.get("components") else _empty_board()
    parts = _split(base)
    if parts is None:
        raise IntentError("BOARD_BASE_INVALID", "当前看板缺少 root 组件", {})
    root, cards = parts
    ordered = _ordered_cards(root, cards)
    notes: list[str] = []
    reply = _clean_text(intent.get("reply"))

    if intent.get("replace") is True:
        new_cards = _compile_widgets(intent.get("widgets"), manifest, notes)
        new_root = dict(root)
        new_root["children"] = [str(card["id"]) for card in new_cards]
        document = _document_from(base, new_root, new_cards)
    else:
        ops = intent.get("ops")
        if ops is None:
            ops = []
        if not isinstance(ops, list):
            raise IntentError("INTENT_OPS_INVALID", "ops 必须是数组", {"ops": type(ops).__name__})
        if ops:
            state = _execute_ops(ordered, ops, manifest, notes)
        else:
            state = ordered
        new_root = dict(root)
        new_root["children"] = [str(card["id"]) for card in state]
        document = _document_from(base, new_root, state)

    diff = card_diff(base, document)
    if diff["applied"] == 0:
        report = validate_board_document(base, manifest)
        return {
            "board": base,
            "validation": report,
            "reply": _final_reply(reply, notes, diff, unchanged=True),
            "appliedCount": 0,
            "diff": diff,
            "unchanged": True,
            "notes": notes,
        }
    report = validate_board_document(document, manifest)
    return {
        "board": document,
        "validation": report,
        "reply": _final_reply(reply, notes, diff, unchanged=False),
        "appliedCount": diff["applied"],
        "diff": diff,
        "unchanged": False,
        "notes": notes,
    }


def _final_reply(reply: str, notes: list[str], diff: dict[str, int], *, unchanged: bool) -> str:
    parts = [reply or ("看板未发生变化。" if unchanged else "已按你的要求调整看板。")]
    if notes:
        parts.append("；".join(dict.fromkeys(notes)))
    parts.append(
        f"当前共 {diff['total']} 张卡片（新增 {diff['added']}、删除 {diff['removed']}、调整 {diff['changed']}）。"
    )
    return "".join(part if part.endswith(("。", "！", "？")) else f"{part}。" for part in parts)


# ------------------------------------------------------------------ 提示词上下文


def describe_binding(card: dict[str, Any], manifest: dict[str, Any]) -> str:
    nodes = _node_index(manifest)
    queues = _queue_index(manifest)
    flows = {str(flow.get("id")): flow for flow in _manifest_flows(manifest)}
    for path in _binding_paths(card):
        segments = [item for item in path.split("/") if item]
        if len(segments) >= 5 and segments[:2] == ["live", "nodes"] and segments[3] in PORT_KEYS:
            node_id, direction, port_id = segments[2], segments[3], segments[4]
            entry = nodes.get(node_id)
            if entry is None:
                return f"节点 {node_id} / {DIRECTION_LABELS.get(direction, direction)} {port_id}"
            flow, node = entry
            port = next(
                (item for item in _ports(node, direction) if str(item.get("id")) == port_id),
                {},
            )
            return (
                f"{flow.get('name') or '流程'} / {node.get('displayName') or node_id} / "
                f"{DIRECTION_LABELS.get(direction, direction)} {port.get('label') or port_id}"
            )
        if len(segments) >= 3 and segments[:2] == ["live", "globals"]:
            return f"全局 {segments[2]}"
        if len(segments) >= 3 and segments[:2] == ["live", "trends"]:
            match = _TREND_PATH.match(path)
            if match:
                flow = flows.get(match.group(2), {})
                metric = "耗时趋势" if match.group(1) == "duration" else "判定趋势"
                return f"{flow.get('name') or match.group(2)} {metric}"
            return f"趋势 {segments[2]}"
        if len(segments) >= 3 and segments[:2] == ["live", "queues"]:
            queue = queues.get(segments[2], {})
            return f"队列 {queue.get('name') or segments[2]}"
        if len(segments) >= 2 and segments[:2] == ["live", "communication"]:
            return "TCP 通信状态"
        if len(segments) >= 2 and segments[:2] == ["live", "stats"]:
            return "运行统计"
    return "无实时绑定"


def summarize_board(board: dict[str, Any] | None, manifest: dict[str, Any]) -> str:
    """当前看板的紧凑摘要：按视觉顺序列 index / id / 组件 / 标题 / 绑定 / layout。"""
    if not isinstance(board, dict) or not board.get("components"):
        return "当前看板为空（没有任何卡片）。"
    parts = _split(board)
    if parts is None:
        return "当前看板缺少 root 组件。"
    root, cards = parts
    ordered = _ordered_cards(root, cards)
    if not ordered:
        return "当前看板为空（没有任何卡片）。"
    lines = [f"当前看板共 {len(ordered)} 张卡片（index 从 1 开始，按视觉顺序）："]
    for info in card_infos(ordered, manifest):
        layout = info["card"].get("layout") or {}
        lines.append(
            f"{info['index']}. id={info['id']} 组件={info['component']} 标题=「{info['title']}」 "
            f"绑定={describe_binding(info['card'], manifest)} "
            f"layout={{x:{layout.get('x')},y:{layout.get('y')},w:{layout.get('w')},h:{layout.get('h')}}}"
        )
    return "\n".join(lines)


def build_manifest_digest(manifest: dict[str, Any]) -> str:
    """精简配方摘要：流程名/id、节点显示名/id、三类端口的 id+label+valueType。"""
    lines: list[str] = ["可用流程与节点（node 填中文显示名或 id；port 填端口 id 或中文 label）："]
    for flow in _manifest_flows(manifest):
        lines.append(f"[{flow.get('name') or '流程'}] id={flow.get('id')}")
        for node in flow.get("nodes", []) or []:
            if not isinstance(node, dict) or not node.get("id"):
                continue
            segments = [f"  {node.get('displayName') or node['id']} (id={node['id']})"]
            for direction in ("outputs", "intermediates", "inputs"):
                ports = _ports(node, direction)
                if not ports:
                    continue
                rendered = ", ".join(
                    f"{port['id']}={port.get('label') or port['id']}({port.get('valueType') or '未知'})"
                    for port in ports
                )
                segments.append(f"{DIRECTION_LABELS[direction]}: {rendered}")
            lines.append(" | ".join(segments))
    queues = [item for item in (manifest.get("queues") or []) if isinstance(item, dict) and item.get("id")]
    if queues:
        lines.append("数据队列：" + "、".join(f"{item['id']}={item.get('name') or item['id']}" for item in queues))
    globals_ = [item for item in (manifest.get("globals") or []) if isinstance(item, dict) and item.get("name")]
    if globals_:
        lines.append("全局变量：" + "、".join(f"{item['name']}({item.get('type') or '未知'})" for item in globals_))
    return "\n".join(lines)
