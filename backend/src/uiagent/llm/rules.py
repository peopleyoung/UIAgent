"""本地规则编排：高置信度指令直接改看板，不调用大模型。

只覆盖能确定性执行的意图（新增/对比/删除/清空），其余一律返回 ``None`` 交给 LLM 通道。
所有产出都会走一遍 :func:`validate_board_document`，校验不过就放弃规则结果。
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

from ..a2ui.board import pack_layouts, validate_board_document
from ..a2ui.protocol import binding, board_document

MAX_CARDS_PER_INSTRUCTION = 6
GRID_COLUMNS = 12
GRID_MAX_ROWS = 24

NEGATION_MARKERS = ("不要", "别", "不用", "不需要", "无需", "不必", "勿", "禁止", "不准")
ADD_VERBS = ("添加", "新增", "加上", "加一", "加个", "加张", "加", "显示", "展示", "固定", "放", "摆", "生成", "来一")
DELETE_MARKERS = ("删除", "删掉", "去掉", "移除", "拿掉")
CLEAR_MARKERS = ("清空", "清除所有", "清除全部", "删除所有", "删除全部", "全部删除", "全部清空")
COMPARE_MARKERS = ("放一起", "放在一起", "并排", "对比", "对照", "比较", "一起看", "摆在一起")

# 改绑/换卡/移动/缩放/「只看」这类指令不是纯新增或纯删除，本地规则无法高置信度执行，
# 一律返回 None 交给意图/操作驱动的 LLM 编排器，避免半执行。
MODIFY_MARKERS = (
    "改成",
    "改为",
    "换成",
    "换绑",
    "替换",
    "调换",
    "对调",
    "移动",
    "挪到",
    "挪动",
    "移到",
    "放大",
    "缩小",
    "调大",
    "调小",
    "调整",
    "只看",
    "仅看",
    "只保留",
    "只留",
    "重新设计",
    "重排",
    "整理",
    "改绑",
    "改名",
    "重命名",
    "修改",
)

QUANTIFIER_MARKERS = ("所有", "全部", "每个", "每张", "每一个", "每一张", "统统", "全都")

# 组件类型关键词：只在「明确点名了节点」或「带量词」时才用于删除，避免误删无关卡片。
COMPONENT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "VisionImage",
        (
            "检测图像",
            "检测图",
            "原始图像",
            "原图",
            "灰度图",
            "二值图",
            "二值化图",
            "叠加图",
            "标注图",
            "图像",
            "图片",
            "画面",
        ),
    ),
    ("RegionTable", ("区域表", "区域列表", "区域")),
    ("OkNgLamp", ("判定灯", "结果灯", "OK/NG", "ok/ng", "判定")),
    ("KpiValue", ("指标卡", "数值卡", "指标", "数值")),
    ("TextValue", ("文本卡", "文本", "文字")),
    ("JsonValue", ("JSON卡", "JSON", "json")),
    ("TrendChart", ("趋势图", "趋势")),
    ("ActionButton", ("按钮",)),
)


# 否定式删除/清空：必须先于任何 DELETE/CLEAR 匹配判定，否则「不要删除 焊接面」会被当成真删除。
NEGATED_DELETE_VERBS = ("删除", "删掉", "删去", "去掉", "移除", "拿掉", "删")
NEGATED_CLEAR_VERBS = ("清空", "清除")
CLAUSE_DELIMITERS = ("，", "。", "！", "？", "；", "、", ",", ";", "!", "?", "\n")

DIRECTION_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("intermediates", ("中间产物", "中间结果", "中间")),
    ("inputs", ("输入", "入参")),
    ("outputs", ("输出", "结果")),
)

KIND_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("orig", ("原图", "原始图像", "原始图")),
    ("regions_count", ("区域数量", "区域个数", "区域总数", "区域数")),
    ("regions", ("区域",)),
    ("verdict", ("OK/NG", "ok/ng", "判定", "OK灯", "NG灯", "结果灯", "灯")),
    ("kpi", ("KPI", "kpi", "指标", "数量", "个数", "数值")),
    ("trend", ("趋势",)),
    ("tcp", ("TCP", "tcp", "通信")),
    ("queue", ("队列",)),
    ("stats", ("统计",)),
    ("text", ("文本", "文字")),
    ("json", ("JSON", "json")),
    ("image", ("图像", "图片", "画面", "图")),
)

GLOBAL_KINDS = ("tcp", "queue", "stats")

VALUE_TYPE_BY_KIND: dict[str, tuple[str, ...]] = {
    "orig": ("image", "gray_image"),
    "image": ("image", "gray_image"),
    "regions": ("regions",),
    "regions_count": ("regions",),
    "verdict": ("boolean",),
    "kpi": ("number", "integer"),
    "text": ("string",),
    "json": ("json",),
}

PORT_PREFERENCE = ("image", "gray_image", "regions", "boolean", "number", "integer", "string", "json")

CARD_SIZES: dict[str, tuple[int, int]] = {
    "VisionImage": (4, 6),
    "RegionTable": (6, 4),
    "OkNgLamp": (4, 2),
    "KpiValue": (3, 2),
    "TextValue": (6, 4),
    "JsonValue": (6, 4),
    "TrendChart": (12, 4),
}

_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


# ------------------------------------------------------------------ 文本解析


def _has_any(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _negates_add(text: str) -> bool:
    pattern = "(" + "|".join(NEGATION_MARKERS) + r")[^，。；,;、]{0,12}(" + "|".join(ADD_VERBS) + ")"
    return re.search(pattern, text) is not None


def _negates_delete(text: str) -> bool:
    """同一分句里删除/清空动词之前出现否定词就判定为否定意图。

    否定词与动词之间允许任意长度的宾语或状语（「不要在看板已经排满的情况下删除第 3 张卡片」），
    但不允许跨过句读：既避免把「删除A，不要删除B」里的两处误当成一个否定，
    也避免「不要等了，删除第 2 张」里前半句的否定词污染后半句的真删除。
    """
    verbs = NEGATED_DELETE_VERBS + NEGATED_CLEAR_VERBS
    negation = re.compile("|".join(NEGATION_MARKERS))
    for match in re.finditer("|".join(verbs), text):
        start = max(text.rfind(delimiter, 0, match.start()) for delimiter in CLAUSE_DELIMITERS) + 1
        if negation.search(text, start, match.start()):
            return True
    return False


def _kinds(text: str) -> list[str]:
    found = [kind for kind, keywords in KIND_KEYWORDS if any(keyword in text for keyword in keywords)]
    if "regions_count" in found:
        found = [kind for kind in found if kind not in ("regions", "kpi")]
    return found


def _direction(text: str) -> str | None:
    for key, keywords in DIRECTION_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return key
    return None


def _ordinal(text: str) -> int | None:
    match = re.search(r"第\s*([0-9一二两三四五六七八九十]+)\s*(?:张|个|块|项)", text)
    if not match:
        return None
    raw = match.group(1)
    return int(raw) if raw.isdigit() else _CN_DIGITS.get(raw)


def _delete_fragment(text: str) -> str:
    match = re.search(r"(?:包含|含有|带有|含|带)\s*[「“\"'‘]?([^，。；,;”\"'’」]{1,24})", text)
    fragment = match.group(1) if match else ""
    if not fragment:
        match = re.search(r"(?:删除|删掉|去掉|移除|拿掉)\s*[「“\"'‘]?([^，。；,;”\"'’」]{1,24})", text)
        fragment = match.group(1) if match else ""
    for word in ("的卡片", "卡片", "组件", "这张", "那个", "的", "所有", "全部"):
        fragment = fragment.replace(word, "")
    return fragment.strip()


# ------------------------------------------------------------------ 看板结构


def _sanitize_id(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", value)
    return cleaned if cleaned and not cleaned[0].isdigit() else f"c_{cleaned}"


def _card_title(card: dict[str, Any]) -> str:
    for key in ("title", "label"):
        value = card.get(key)
        if isinstance(value, str) and value:
            return value
    return str(card.get("id", ""))


def _binding_paths(card: dict[str, Any]) -> list[str]:
    paths: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            target = value.get("@path")
            if isinstance(target, str):
                paths.append(target)
                return
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(card)
    return sorted(paths)


def _binding_signature(card: dict[str, Any]) -> tuple[str, ...]:
    """ "同一张卡片"的判据：组件类型 + 绑定路径。用于新增时去重，不看位置与标题。"""
    return (str(card.get("component", "")), *_binding_paths(card))


def _card_signature(card: dict[str, Any]) -> tuple[str, ...]:
    """完整签名：组件 + 绑定路径 + 整份规范化组件字典（含 layout 与纯文本 title/label）。

    移动卡片或改标题都会让签名变化，从而在 :func:`card_diff` 里记为"调整"。
    """
    normalized = {key: value for key, value in card.items() if key != "id"}
    return (
        str(card.get("component", "")),
        *_binding_paths(card),
        json.dumps(normalized, sort_keys=True, ensure_ascii=False, default=str),
    )


def _layouts_of(cards: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    layouts: dict[str, dict[str, int]] = {}
    for card in cards:
        layout = card.get("layout")
        if isinstance(layout, dict) and all(key in layout for key in ("x", "y", "w", "h")):
            layouts[str(card.get("id"))] = {key: int(layout[key]) for key in ("x", "y", "w", "h")}
    return layouts


def _occupied(layouts: dict[str, dict[str, int]]) -> set[tuple[int, int]]:
    cells: set[tuple[int, int]] = set()
    for layout in layouts.values():
        for dx in range(layout["w"]):
            for dy in range(layout["h"]):
                cells.add((layout["x"] + dx, layout["y"] + dy))
    return cells


def _find_slot(cells: set[tuple[int, int]], width: int, height: int) -> tuple[int, int] | None:
    for y in range(0, GRID_MAX_ROWS - height + 1):
        for x in range(0, GRID_COLUMNS - width + 1):
            if all((x + dx, y + dy) not in cells for dx in range(width) for dy in range(height)):
                return x, y
    return None


def _find_band(cells: set[tuple[int, int]], height: int) -> int | None:
    for y in range(0, GRID_MAX_ROWS - height + 1):
        if all((x, y + dy) not in cells for x in range(GRID_COLUMNS) for dy in range(height)):
            return y
    return None


def _unique_id(candidate: str, taken: set[str]) -> str:
    if candidate not in taken:
        return candidate
    index = 2
    while f"{candidate}_{index}" in taken:
        index += 1
    return f"{candidate}_{index}"


def _split(base: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    components = [dict(item) for item in base.get("components", []) if isinstance(item, dict)]
    root = next((item for item in components if item.get("id") == "root"), None)
    if root is None:
        return None
    return root, [item for item in components if item.get("id") != "root"]


def _document(base: dict[str, Any], root: dict[str, Any], cards: list[dict[str, Any]]) -> dict[str, Any]:
    root["children"] = [str(card["id"]) for card in cards]
    return board_document([root, *cards], title=str(base.get("title") or "UIAgent 看板"), note="本地规则编排")


# ------------------------------------------------------------------ 卡片构造


PORT_KEYS = {"inputs": "inputPorts", "outputs": "outputPorts", "intermediates": "intermediatePorts"}


def _ports(node: dict[str, Any], direction: str) -> list[dict[str, Any]]:
    return [port for port in node.get(PORT_KEYS[direction], []) if isinstance(port, dict) and port.get("id")]


def _pick_port(node: dict[str, Any], direction: str | None, kind: str | None) -> tuple[str, dict[str, Any]] | None:
    if direction:
        order = [direction]
    elif kind == "orig":
        order = ["inputs", "outputs", "intermediates"]
    else:
        order = ["outputs", "intermediates", "inputs"]
    wanted = VALUE_TYPE_BY_KIND.get(kind or "", ())
    for key in order:
        ports = _ports(node, key)
        if not ports:
            continue
        if wanted:
            for port in ports:
                if port.get("valueType") in wanted:
                    return key, port
            continue
        for value_type in PORT_PREFERENCE:
            for port in ports:
                if port.get("valueType") == value_type:
                    return key, port
    return None


def _card(
    node: dict[str, Any], flow: dict[str, Any], direction: str, port: dict[str, Any], kind: str
) -> dict[str, Any]:
    node_id = str(node["id"])
    base = f"/live/nodes/{node_id}/{direction}/{port['id']}"
    title = f"{flow.get('name') or '流程'} {node.get('displayName') or node_id} {port.get('label') or port['id']}"
    value_type = port.get("valueType")
    if kind == "regions_count":
        return {
            "component": "KpiValue",
            "label": f"{title} 数量",
            "value": binding(f"{base}/count"),
            "unit": "个",
            "tone": "neutral",
        }
    if kind in ("orig", "image") or value_type in ("image", "gray_image"):
        return {
            "component": "VisionImage",
            "title": title,
            "caption": str(node.get("displayName") or ""),
            "imageId": binding(f"{base}/imageId"),
            "imageUrl": binding(f"{base}/imageUrl"),
            "overlays": binding(f"{base}/overlays"),
            "status": binding(f"/live/nodes/{node_id}/meta/status"),
            "verdict": binding(f"/live/nodes/{node_id}/meta/okNg"),
            "showOverlays": True,
        }
    if kind == "regions" or value_type == "regions":
        return {
            "component": "RegionTable",
            "title": title,
            "rows": binding(f"{base}/items"),
            "columns": ["id", "area", "bbox", "centroid"],
            "maxRows": 20,
        }
    if kind == "verdict" or value_type == "boolean":
        return {
            "component": "OkNgLamp",
            "label": title,
            "value": binding(base),
            "subtext": binding(f"/live/nodes/{node_id}/meta/status"),
        }
    if kind == "text" or value_type == "string":
        return {"component": "TextValue", "label": title, "text": binding(base), "multiline": True}
    if kind == "json" or value_type == "json":
        return {"component": "JsonValue", "label": title, "value": binding(base)}
    return {"component": "KpiValue", "label": title, "value": binding(base), "unit": "", "tone": "neutral"}


def _global_cards(kind: str, manifest: dict[str, Any], text: str) -> list[dict[str, Any]]:
    if kind == "tcp":
        return [{"component": "JsonValue", "label": "TCP 通信状态", "value": binding("/live/communication")}]
    if kind == "stats":
        return [
            {
                "component": "KpiValue",
                "label": "累计运行次数",
                "value": binding("/live/stats/runsTotal"),
                "unit": "次",
                "tone": "neutral",
            }
        ]
    if kind == "queue":
        queues = [item for item in manifest.get("queues", []) if item.get("id")]
        named = [item for item in queues if str(item.get("name") or "") in text]
        return [
            {
                "component": "JsonValue",
                "label": f"队列 {item.get('name') or item['id']}",
                "value": binding(f"/live/queues/{item['id']}"),
            }
            for item in (named or queues)[:MAX_CARDS_PER_INSTRUCTION]
        ]
    return []


def _trend_card(flow: dict[str, Any], text: str) -> dict[str, Any]:
    duration = "耗时" in text
    key = "duration" if duration else "verdict"
    label = f"{flow.get('name') or '流程'} " + ("耗时趋势" if duration else "判定趋势（1=OK，0=NG，-1=异常）")
    return {
        "component": "TrendChart",
        "label": label,
        "values": binding(f"/live/trends/{key}:{flow['id']}"),
        "maxPoints": 60,
        "unit": "ms" if duration else "",
    }


# ------------------------------------------------------------------ 实体解析


def _mention_index(text: str, keys: list[str]) -> int | None:
    lowered = text.lower()
    best: int | None = None
    for key in keys:
        if not key:
            continue
        index = lowered.find(key.lower())
        if index >= 0 and (best is None or index < best):
            best = index
    return best


def _node_keys(node: dict[str, Any]) -> list[str]:
    display = str(node.get("displayName") or "")
    keys = [display, display.rsplit(" ", 1)[0] if " " in display else "", str(node.get("id") or "")]
    return [key for key in keys if key]


def _mentioned_nodes(text: str, manifest: dict[str, Any]) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """按出现顺序返回被点名的节点；点名了流程时只在该流程内找节点。"""
    candidates = _mentioned_flows(text, manifest) or list(manifest.get("flows", []))
    hits: list[tuple[int, dict[str, Any], dict[str, Any]]] = []
    for flow in candidates:
        for node in flow.get("nodes", []):
            index = _mention_index(text, _node_keys(node))
            if index is not None:
                hits.append((index, flow, node))
    hits.sort(key=lambda item: item[0])
    return [(flow, node) for _, flow, node in hits]


def _mentioned_flows(text: str, manifest: dict[str, Any]) -> list[dict[str, Any]]:
    hits: list[tuple[int, dict[str, Any]]] = []
    for flow in manifest.get("flows", []):
        index = _mention_index(text, [str(flow.get("name") or ""), str(flow.get("id") or "")])
        if index is not None:
            hits.append((index, flow))
    hits.sort(key=lambda item: item[0])
    return [flow for _, flow in hits]


_NODE_PATH_RE = re.compile(r"^/live/nodes/([^/]+)/")
_TREND_PATH_RE = re.compile(r"^/live/trends/(?:duration|verdict):(.+)$")


def _card_node_id(card: dict[str, Any]) -> str | None:
    for path in _binding_paths(card):
        match = _NODE_PATH_RE.match(path)
        if match:
            return match.group(1)
    return None


def _node_flow_index(manifest: dict[str, Any]) -> dict[str, str]:
    index: dict[str, str] = {}
    for flow in manifest.get("flows", []):
        for node in flow.get("nodes", []):
            if isinstance(node, dict) and node.get("id"):
                index[str(node["id"])] = str(flow.get("id") or "")
    return index


def _card_flow_id(card: dict[str, Any], node_flow: dict[str, str]) -> str | None:
    node_id = _card_node_id(card)
    if node_id and node_id in node_flow:
        return node_flow[node_id]
    for path in _binding_paths(card):
        match = _TREND_PATH_RE.match(path)
        if match:
            return match.group(1)
    return None


def _components_mentioned(text: str) -> set[str]:
    return {component for component, keywords in COMPONENT_KEYWORDS if any(keyword in text for keyword in keywords)}


def _structured_delete(text: str, manifest: dict[str, Any]) -> Callable[[dict[str, Any], int], bool] | None:
    """按「点名的节点 / 流程 + 组件类型 / 带量词的组件类型」构造删除判据。

    只在能高置信度判定时返回判据；一个条件都没命中时返回 ``None``，由调用方回退到
    标题子串匹配或直接交给 LLM，绝不误删无关卡片。
    """
    nodes = _mentioned_nodes(text, manifest)
    flows = _mentioned_flows(text, manifest)
    components = _components_mentioned(text)
    if not nodes and not (flows and components) and not (components and _has_any(text, QUANTIFIER_MARKERS)):
        return None
    node_flow = _node_flow_index(manifest)
    node_ids = {str(node["id"]) for _, node in nodes}
    flow_ids = {str(flow.get("id") or "") for flow in flows}

    def predicate(card: dict[str, Any], _index: int) -> bool:
        if components and str(card.get("component") or "") not in components:
            return False
        if node_ids and _card_node_id(card) not in node_ids:
            return False
        if flow_ids and not node_ids and _card_flow_id(card, node_flow) not in flow_ids:
            return False
        return True

    return predicate


def _representative_node(flow: dict[str, Any], kind: str | None) -> dict[str, Any] | None:
    wanted = VALUE_TYPE_BY_KIND.get(kind or "", ())
    for node in flow.get("nodes", []):
        for direction in ("outputs", "intermediates", "inputs"):
            for port in _ports(node, direction):
                if wanted and port.get("valueType") in wanted:
                    return node
    nodes = flow.get("nodes", [])
    return nodes[0] if nodes else None


def _resolve_segment(
    segment: str,
    manifest: dict[str, Any],
    fallback: tuple[dict[str, Any], dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """把一段自然语言解析成待新增的卡片（不含 id / layout）。"""
    kinds = _kinds(segment)
    direction = _direction(segment)
    cards: list[dict[str, Any]] = []

    for global_kind in [item for item in kinds if item in GLOBAL_KINDS]:
        cards.extend(_global_cards(global_kind, manifest, segment))

    if "trend" in kinds:
        flows = _mentioned_flows(segment, manifest) or ([fallback[0]] if fallback else [])
        cards.extend(_trend_card(flow, segment) for flow in flows[:MAX_CARDS_PER_INSTRUCTION])

    node_kinds = [item for item in kinds if item not in GLOBAL_KINDS and item != "trend"]
    if not node_kinds and not cards and direction is None:
        return cards

    scopes = _mentioned_nodes(segment, manifest) or ([fallback] if fallback else [])
    wanted_kinds: list[str | None] = list(node_kinds) or [None]
    if not scopes:
        for flow in _mentioned_flows(segment, manifest):
            for wanted in wanted_kinds:
                node = _representative_node(flow, wanted)
                if node is not None:
                    scopes.append((flow, node))
    if not scopes:
        return cards

    for flow, node in scopes:
        for wanted in wanted_kinds:
            picked = _pick_port(node, direction, wanted)
            if picked is None:
                continue
            cards.append(_card(node, flow, picked[0], picked[1], wanted or ""))
    return cards


# ------------------------------------------------------------------ 组装


def _assemble(base: dict[str, Any], new_cards: list[dict[str, Any]], *, side_by_side: bool) -> dict[str, Any] | None:
    parts = _split(base)
    if parts is None:
        return None
    root, cards = parts
    taken = {str(card.get("id")) for card in cards}
    signatures = {_binding_signature(card): card for card in cards}

    kept: list[dict[str, Any]] = []
    replaced: dict[str, dict[str, Any]] = {}
    for card in new_cards:
        existing = signatures.get(_binding_signature(card))
        if existing is not None:
            replaced[str(existing["id"])] = {**card, "id": existing["id"], "layout": existing.get("layout")}
            continue
        card = dict(card)
        card["id"] = _unique_id(
            _sanitize_id(f"{str(card.get('component', 'card')).lower()}_{len(cards) + len(kept) + 1}"), taken
        )
        taken.add(str(card["id"]))
        kept.append(card)

    merged = [replaced.get(str(card.get("id")), card) for card in cards] + kept
    cells = _occupied(_layouts_of(cards))

    if side_by_side and len(kept) == 2:
        height = max(CARD_SIZES.get(str(card["component"]), (6, 4))[1] for card in kept)
        band = _find_band(cells, min(height, GRID_MAX_ROWS))
        if band is not None:
            kept[0]["layout"] = {"x": 0, "y": band, "w": GRID_COLUMNS // 2, "h": height}
            kept[1]["layout"] = {"x": GRID_COLUMNS // 2, "y": band, "w": GRID_COLUMNS // 2, "h": height}
            cells |= _occupied({str(card["id"]): card["layout"] for card in kept})

    for card in kept:
        if "layout" in card:
            continue
        width, height = CARD_SIZES.get(str(card.get("component")), (6, 4))
        slot = _find_slot(cells, width, height)
        if slot is not None:
            card["layout"] = {"x": slot[0], "y": slot[1], "w": width, "h": height}
            cells |= _occupied({str(card["id"]): card["layout"]})

    if any("layout" not in card for card in kept):
        for card in merged:
            card.pop("layout", None)
        sizes = [CARD_SIZES.get(str(card.get("component")), (6, 4)) for card in merged]
        for card, layout in zip(merged, pack_layouts(sizes), strict=True):
            card["layout"] = layout

    return _document(base, root, merged)


def _clear(base: dict[str, Any]) -> dict[str, Any] | None:
    parts = _split(base)
    if parts is None:
        return None
    root, _ = parts
    return _document(base, root, [])


def _delete(
    base: dict[str, Any],
    predicate: Callable[[dict[str, Any], int], bool],
) -> tuple[dict[str, Any], list[str]] | None:
    parts = _split(base)
    if parts is None:
        return None
    root, cards = parts
    order = [str(child) for child in root.get("children", [])]
    ordered = sorted(cards, key=lambda card: order.index(str(card["id"])) if str(card["id"]) in order else len(order))
    removed = [card for index, card in enumerate(ordered) if predicate(card, index)]
    if not removed:
        return None
    removed_ids = {str(card["id"]) for card in removed}
    kept = [card for card in cards if str(card["id"]) not in removed_ids]
    return _document(base, root, kept), [_card_title(card) for card in removed]


# ------------------------------------------------------------------ 入口


def apply_rules(
    instruction: str,
    manifest: dict[str, Any],
    board: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """尝试用本地规则执行指令；无法高置信度处理时返回 ``None``。"""
    text = (instruction or "").strip()
    if not text or not isinstance(board, dict) or not board.get("components"):
        return None

    if _negates_delete(text):
        return None

    if _has_any(text, MODIFY_MARKERS):
        return None

    if _has_any(text, DELETE_MARKERS) and _has_any(text, ADD_VERBS):
        return None

    if _has_any(text, CLEAR_MARKERS):
        document = _clear(board)
        return _finish(board, document, "已清空画布，只保留根网格。", manifest) if document else None

    if _has_any(text, DELETE_MARKERS):
        ordinal = _ordinal(text)
        if ordinal is not None:
            result = _delete(board, lambda card, index: index == ordinal - 1)
            if result is None:
                return None
            document, titles = result
            return _finish(board, document, f"已删除第 {ordinal} 张卡片：{'、'.join(titles)}。", manifest)
        predicate = _structured_delete(text, manifest)
        if predicate is not None:
            result = _delete(board, predicate)
            if result is None:
                return None
            document, titles = result
            return _finish(board, document, f"已删除匹配的卡片：{'、'.join(titles)}。", manifest)
        fragment = _delete_fragment(text)
        if not fragment:
            return None
        needle = fragment.lower().replace(" ", "")
        result = _delete(board, lambda card, index: needle in _card_title(card).lower().replace(" ", ""))
        if result is None:
            return None
        document, titles = result
        return _finish(board, document, f"已删除标题包含「{fragment}」的卡片：{'、'.join(titles)}。", manifest)

    if _negates_add(text):
        return None

    if _has_any(text, COMPARE_MARKERS):
        segments = [part for part in re.split(r"[和与跟同、]|以及", text) if part.strip()]
        if len(segments) >= 2:
            first = _resolve_segment(segments[0], manifest, None)
            mentioned = _mentioned_nodes(segments[0], manifest)
            second = _resolve_segment(segments[1], manifest, mentioned[0] if mentioned else None)
            pair = first[:1] + second[:1]
            if len(pair) == 2:
                document = _assemble(board, pair, side_by_side=True)
                if document is not None:
                    title_text = "、".join(_card_title(card) for card in pair)
                    return _finish(board, document, f"已把「{title_text}」并排放在同一行，便于对比。", manifest)

    if not _has_any(text, ADD_VERBS):
        return None

    cards = _resolve_segment(text, manifest, None)[:MAX_CARDS_PER_INSTRUCTION]
    if not cards:
        return None
    document = _assemble(board, cards, side_by_side=False)
    if document is None:
        return None
    title_text = "、".join(_card_title(card) for card in cards)
    return _finish(board, document, f"已按本地规则处理：{title_text}。", manifest)


def _finish(
    base: dict[str, Any], document: dict[str, Any], headline: str, manifest: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    report = validate_board_document(document, manifest)
    if not report["ok"]:
        return None
    diff = card_diff(base, document)
    reply = (
        f"{headline}当前共 {diff['total']} 张卡片"
        f"（新增 {diff['added']}、删除 {diff['removed']}、调整 {diff['changed']}）。"
    )
    return {
        "board": document,
        "validation": report,
        "reply": reply,
        "appliedCount": diff["applied"],
        "diff": diff,
    }


def card_diff(before: dict[str, Any] | None, after: dict[str, Any] | None) -> dict[str, int]:
    """按 id + 绑定签名比较两份看板，返回新增/删除/调整数量与卡片总数。"""

    def index(document: dict[str, Any] | None) -> dict[str, tuple[str, ...]]:
        if not isinstance(document, dict):
            return {}
        return {
            str(card.get("id")): _card_signature(card)
            for card in document.get("components", [])
            if isinstance(card, dict) and card.get("id") != "root"
        }

    old, new = index(before), index(after)
    added = [key for key in new if key not in old]
    removed = [key for key in old if key not in new]
    changed = [key for key in new if key in old and new[key] != old[key]]
    return {
        "added": len(added),
        "removed": len(removed),
        "changed": len(changed),
        "total": len(new),
        "applied": len(added) + len(removed) + len(changed),
    }
