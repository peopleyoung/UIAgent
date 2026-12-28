"""看板服务：默认看板生成、草稿/发布/版本/撤销/回滚、模板与导入导出。"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

from ..config import Settings
from ..storage.db import Storage
from .catalog import A2uiError, validate_messages
from .protocol import binding, board_document, board_messages
from .validator import validate_board


def card_id(prefix: str, node_id: str) -> str:
    return f"{prefix}_{node_id.replace('-', '')}"


def _find_node(flow: dict[str, Any], op_suffix: str, output_port: str) -> dict[str, Any] | None:
    for node in flow.get("nodes", []):
        if not str(node.get("opId", "")).endswith(op_suffix):
            continue
        ports = {port["id"] for port in node.get("outputPorts", [])}
        if output_port in ports:
            return node
    return None


def _find_image_node(flow: dict[str, Any]) -> dict[str, Any] | None:
    node = _find_node(flow, "region-display", "image")
    if node is not None:
        return node
    for candidate in flow.get("nodes", []):
        for port in candidate.get("outputPorts", []):
            if port.get("valueType") == "image":
                return candidate
    return None


def pack_layouts(sizes: list[tuple[int, int]]) -> list[dict[str, int]]:
    """按 12 列网格从左到右、从上到下排布卡片，保证不重叠。"""
    layouts: list[dict[str, int]] = []
    x = 0
    y = 0
    row_height = 0
    for width, height in sizes:
        if x + width > 12:
            x = 0
            y += row_height
            row_height = 0
        layouts.append({"x": x, "y": y, "w": width, "h": height})
        x += width
        row_height = max(row_height, height)
    return layouts


def build_default_board(manifest: dict[str, Any]) -> dict[str, Any]:
    flows = manifest.get("flows", [])
    cards: list[dict[str, Any]] = []
    sizes: list[tuple[int, int]] = []

    station_flows = flows[:3]
    for flow in station_flows:
        node = _find_image_node(flow)
        if node is not None:
            node_id = node["id"]
            verdict_node = _find_node(flow, "condition-check", "ok_ng")
            verdict_path = (
                f"/live/nodes/{verdict_node['id']}/outputs/ok_ng"
                if verdict_node is not None
                else f"/live/nodes/{node_id}/meta/okNg"
            )
            cards.append(
                {
                    "id": card_id("img", node_id),
                    "component": "VisionImage",
                    "title": f"{flow.get('name') or '流程'} 检测图像",
                    "caption": node.get("displayName", ""),
                    "imageId": binding(f"/live/nodes/{node_id}/outputs/image/imageId"),
                    "imageUrl": binding(f"/live/nodes/{node_id}/outputs/image/imageUrl"),
                    "overlays": binding(f"/live/nodes/{node_id}/outputs/image/overlays"),
                    "status": binding(f"/live/nodes/{node_id}/meta/status"),
                    "verdict": binding(verdict_path),
                    "showOverlays": True,
                }
            )
            sizes.append((4, 6))

    for flow in station_flows:
        node = _find_node(flow, "condition-check", "ok_ng")
        if node is not None:
            node_id = node["id"]
            cards.append(
                {
                    "id": card_id("lamp", node_id),
                    "component": "OkNgLamp",
                    "label": f"{flow.get('name') or '流程'} 判定",
                    "value": binding(f"/live/nodes/{node_id}/outputs/ok_ng"),
                    "subtext": binding(f"/live/nodes/{node_id}/meta/status"),
                }
            )
            sizes.append((4, 2))

    region_flow = next((f for f in flows if _find_node(f, "region-display", "regions") is not None), None)
    if region_flow is not None:
        node = _find_node(region_flow, "region-display", "regions")
        assert node is not None
        node_id = node["id"]
        cards.append(
            {
                "id": card_id("regions", node_id),
                "component": "RegionTable",
                "title": f"{region_flow.get('name') or '流程'} 缺陷区域",
                "rows": binding(f"/live/nodes/{node_id}/outputs/regions/items"),
                "columns": ["id", "area", "bbox", "centroid"],
                "maxRows": 20,
            }
        )
        sizes.append((6, 4))

    text_flow = next((f for f in reversed(flows) if _find_node(f, "format-text", "text") is not None), None)
    if text_flow is not None:
        node = _find_node(text_flow, "format-text", "text")
        assert node is not None
        node_id = node["id"]
        cards.append(
            {
                "id": card_id("text", node_id),
                "component": "TextValue",
                "label": f"{text_flow.get('name') or '流程'} 输出文本",
                "text": binding(f"/live/nodes/{node_id}/outputs/text"),
                "multiline": True,
            }
        )
        sizes.append((6, 4))

    tone_by_name = {"ProductNG": "bad", "ProductOK": "good", "ProductRate": "good"}
    for item in manifest.get("globals", []):
        name = item.get("name")
        if not name:
            continue
        cards.append(
            {
                "id": f"kpi_{name}",
                "component": "KpiValue",
                "label": name,
                "value": binding(f"/live/globals/{name}"),
                "unit": "%" if name.endswith("Rate") else "件",
                "subtext": item.get("comment") or "",
                "tone": tone_by_name.get(name, "neutral"),
            }
        )
        sizes.append((3, 2))

    if flows:
        flow = flows[0]
        cards.append(
            {
                "id": f"trend_{str(flow.get('id', '')).replace('-', '')}",
                "component": "TrendChart",
                "label": f"{flow.get('name') or '流程'} 判定趋势（1=OK，0=NG，-1=异常）",
                "values": binding(f"/live/trends/verdict:{flow.get('id')}"),
                "maxPoints": 60,
                "unit": "",
            }
        )
        sizes.append((12, 4))

    layouts = pack_layouts(sizes)
    for card, layout in zip(cards, layouts, strict=True):
        card["layout"] = layout

    root = {
        "id": "root",
        "component": "BoardGrid",
        "columns": 12,
        "rowHeight": 96,
        "children": [card["id"] for card in cards],
    }
    return board_document([root, *cards], title="UIAgent 默认看板", note="按方案清单自动生成")


def build_template_board() -> dict[str, Any]:
    components: list[dict[str, Any]] = [
        {"id": "root", "component": "BoardGrid", "columns": 12, "rowHeight": 96, "children": ["kpi_total", "btn_run"]},
        {
            "id": "kpi_total",
            "component": "KpiValue",
            "label": "产品总数",
            "value": binding("/live/globals/ProductTotal"),
            "unit": "件",
            "tone": "neutral",
            "layout": {"x": 0, "y": 0, "w": 6, "h": 2},
        },
        {
            "id": "btn_run",
            "component": "ActionButton",
            "label": "运行当前流程",
            "action": {"event": {"name": "flow.run", "context": {"flowId": ""}}},
            "layout": {"x": 6, "y": 0, "w": 6, "h": 2},
        },
    ]
    return board_document(components, title="看板模板", note="最小可用模板")


def validate_board_document(board: dict[str, Any], manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """官方校验（消息视角）+ 自定义严格校验；传入 ``manifest`` 时附带活绑定校验。"""
    result = validate_board(board, manifest)
    errors = list(result["errors"])
    try:
        validate_messages(board_messages(board))
    except A2uiError as exc:
        errors.append({"code": exc.code, "message": exc.message, "details": exc.details})
    return {"ok": not errors, "errors": errors, "warnings": result["warnings"]}


def _normalized(document: Any) -> str:
    """忽略 ``updatedAt`` 的规范化序列化，用于判断两份看板是否等价。"""
    if not isinstance(document, dict):
        return ""
    return json.dumps(
        {key: value for key, value in document.items() if key != "updatedAt"},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )


class BoardService:
    DRAFT_HISTORY_KEEP = 50

    def __init__(
        self,
        storage: Storage,
        settings: Settings,
        *,
        manifest_provider: Callable[[], dict[str, Any]] | None = None,
        emit: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.storage = storage
        self.settings = settings
        self._manifest_provider = manifest_provider
        self._emit = emit

    def _manifest(self) -> dict[str, Any] | None:
        if self._manifest_provider is None:
            return None
        try:
            return self._manifest_provider()
        except Exception:  # pragma: no cover - 尚未导入方案时跳过活绑定校验
            return None

    def _publish_event(self, event: dict[str, Any]) -> None:
        if self._emit is None:
            return
        try:
            self._emit(event)
        except Exception:  # pragma: no cover - 广播失败不影响本次写库
            pass

    def get(self, scheme_id: str) -> dict[str, Any]:
        board = self.storage.get_board(scheme_id)
        return {
            "draft": board["draft"],
            "published": board["published"],
            "updatedAt": board["updatedAt"],
            "draftRevision": board.get("draftRevision", 0),
            "publishedVersion": self.storage.published_version(scheme_id),
            "versions": self.storage.list_board_versions(scheme_id, self.settings.board_version_keep),
        }

    def draft(self, scheme_id: str) -> dict[str, Any] | None:
        return self.storage.get_board(scheme_id)["draft"]

    def published(self, scheme_id: str) -> dict[str, Any] | None:
        return self.storage.get_board(scheme_id)["published"]

    def template(self) -> dict[str, Any]:
        """导出最小模板看板（纯读，绝不改动草稿）。"""
        return build_template_board()

    def ensure_default(self, scheme_id: str, manifest: dict[str, Any]) -> dict[str, Any]:
        board = self.storage.get_board(scheme_id)
        if board["draft"] is None and board["published"] is None:
            default = build_default_board(manifest)
            self.storage.save_board_draft(scheme_id, default)
            return default
        return board["draft"] or board["published"]

    def save_draft(
        self,
        scheme_id: str,
        board: dict[str, Any],
        *,
        record_history: bool = False,
        origin: str | None = None,
    ) -> dict[str, Any]:
        document = board if "components" in board else board_document(list(board.get("components", [])))
        document.setdefault("formatVersion", 1)
        manifest = self._manifest()
        report = validate_board_document(document, manifest)
        if not report["ok"]:
            raise A2uiError(
                "BOARD_INVALID", "看板校验未通过", {"errors": report["errors"], "warnings": report["warnings"]}
            )
        current = self.storage.get_board(scheme_id)
        if current["draft"] is not None and _normalized(current["draft"]) == _normalized(document):
            return {
                "board": current["draft"],
                "validation": report,
                "unchanged": True,
                "revision": current.get("draftRevision", 0),
            }
        document["updatedAt"] = time.time()
        if record_history and current["draft"] is not None:
            self.storage.push_board_history(scheme_id, current["draft"], keep=self.DRAFT_HISTORY_KEEP)
        revision = self.storage.save_board_draft(scheme_id, document)
        self._publish_event(
            {
                "type": "board.draft.updated",
                "schemeId": scheme_id,
                "version": revision,
                "revision": revision,
                "origin": origin,
                "at": time.time(),
            }
        )
        return {"board": document, "validation": report, "unchanged": False, "revision": revision}

    def publish(self, scheme_id: str, note: str = "", *, origin: str | None = None) -> dict[str, Any]:
        board = self.storage.get_board(scheme_id)
        document = board["draft"] or board["published"]
        if document is None:
            raise A2uiError("BOARD_MISSING", "没有可发布的看板草稿", {})
        report = validate_board_document(document, self._manifest())
        if not report["ok"]:
            raise A2uiError("BOARD_INVALID", "看板校验未通过，无法发布", {"errors": report["errors"]})
        version = self.storage.publish_board(scheme_id, document, note=note, keep=self.settings.board_version_keep)
        self._publish_event(
            {
                "type": "board.published",
                "schemeId": scheme_id,
                "version": version,
                "origin": origin,
                "note": note,
                "at": time.time(),
            }
        )
        return {"version": version, "board": document, "validation": report}

    def undo(self, scheme_id: str, *, origin: str | None = None) -> dict[str, Any]:
        """弹出草稿撤销栈，恢复上一次修改前的草稿；空栈拒绝，绝不静默回退到模板。"""
        record = self.storage.pop_board_history(scheme_id)
        if record is None:
            raise A2uiError("UNDO_EMPTY", "没有可撤销的草稿修改", {})
        document = record["payload"]
        report = validate_board_document(document, self._manifest())
        if not report["ok"]:
            raise A2uiError("BOARD_INVALID", "历史草稿校验未通过，拒绝撤销", {"errors": report["errors"]})
        revision = self.storage.save_board_draft(scheme_id, document)
        self._publish_event(
            {
                "type": "board.draft.updated",
                "schemeId": scheme_id,
                "version": revision,
                "revision": revision,
                "origin": origin,
                "at": time.time(),
            }
        )
        return {
            "board": document,
            "restoredFrom": "history",
            "hint": f"已撤销上一次草稿修改，还可撤销 {record['remaining']} 次",
            "remaining": record["remaining"],
            "revision": revision,
            "validation": report,
        }

    def rollback(self, scheme_id: str, version: int, *, origin: str | None = None) -> dict[str, Any]:
        record = self.storage.get_board_version(scheme_id, version)
        if record is None:
            raise A2uiError("BOARD_VERSION_NOT_FOUND", f"看板版本不存在：{version}", {"version": version})
        document = record["payload"]
        report = validate_board_document(document, self._manifest())
        if not report["ok"]:
            raise A2uiError("BOARD_INVALID", "历史版本校验未通过，拒绝回滚", {"errors": report["errors"]})
        revision = self.storage.save_board_draft(scheme_id, document)
        new_version = self.storage.publish_board(
            scheme_id, document, note=f"rollback to v{version}", keep=self.settings.board_version_keep
        )
        self._publish_event(
            {
                "type": "board.draft.updated",
                "schemeId": scheme_id,
                "version": revision,
                "revision": revision,
                "origin": origin,
                "at": time.time(),
            }
        )
        self._publish_event(
            {
                "type": "board.published",
                "schemeId": scheme_id,
                "version": new_version,
                "origin": origin,
                "note": f"rollback to v{version}",
                "at": time.time(),
            }
        )
        return {"version": new_version, "restoredFrom": version, "board": document, "revision": revision}

    def export(self, scheme_id: str) -> dict[str, Any]:
        board = self.storage.get_board(scheme_id)
        document = board["published"] or board["draft"]
        if document is None:
            raise A2uiError("BOARD_MISSING", "没有可导出的看板", {})
        return document

    def import_board(self, scheme_id: str, payload: dict[str, Any], *, origin: str | None = None) -> dict[str, Any]:
        if not isinstance(payload, dict) or not isinstance(payload.get("components"), list):
            raise A2uiError("BOARD_IMPORT_INVALID", "导入文件缺少 components 数组", {})
        return self.save_draft(scheme_id, payload, record_history=True, origin=origin)
