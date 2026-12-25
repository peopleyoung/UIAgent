from __future__ import annotations

from collections import Counter
from typing import Any
from uuid import UUID, uuid5

from .validator import CATALOG, VISION, validate_document


def stable_uuid(namespace: UUID, key: str) -> str:
    return str(uuid5(namespace, key))


def _first_readable_port(node: dict[str, Any]) -> str | None:
    for port in node.get("outputPorts", []):
        if port.get("readable"):
            return str(port["portId"])
    return None


def generate(manifest: dict[str, Any]) -> dict[str, Any]:
    """Stable UUIDs and layout, with no gateway or network dependency."""
    namespace = UUID(manifest["schemeId"])

    def uid(key: str) -> str:
        return stable_uuid(namespace, "rules/v1/" + key)

    document_id = uid("document")
    spec: dict[str, Any] = {
        "schemaVersion": "1.0",
        "documentId": document_id,
        "revision": 1,
        "bindings": [],
        "actions": [],
        "paramBindings": [],
    }
    model: dict[str, Any] = {
        "flows": {},
        "queues": {q["uuid"]: {"depth": 0, "capacity": q.get("cacheRows", 256), "oldestWaitMs": 0} for q in manifest.get("queues", [])},
        "statistics": {"statsEpoch": 0, "total": 0, "ok": 0, "ng": 0, "rate": 0, "series": [], "rows": []},
        "communication": {"status": "listening", "pending": 0, "lastEventAt": "", "logs": []},
        "parameters": {},
    }
    components: list[dict[str, Any]] = []
    items: list[dict[str, Any]] = []

    def add(kind: str, key: str, props: dict[str, Any], rect: tuple[int, int, int, int]) -> dict[str, Any]:
        cid = "c_" + UUID(uid(key)).hex
        c = {"id": cid, "component": kind, **props}
        components.append(c)
        x, y, w, h = rect
        items.append({"componentId": cid, "x": x, "y": y, "w": w, "h": h})
        return c

    flows = manifest.get("flows", [])
    nodes = manifest.get("nodes", [])
    stations = [f for f in flows if f.get("role") == "station"] or list(flows)
    station_ids = {f["uuid"] for f in stations}
    fallback_node = next(
        (n for n in nodes if n.get("flowId") in station_ids and _first_readable_port(n) is not None),
        next((n for n in nodes if _first_readable_port(n) is not None), None),
    )

    def bind(
        c: dict[str, Any],
        prop: str,
        path: str,
        typ: str,
        node: dict[str, Any] | None = fallback_node,
        port: str | None = None,
    ) -> None:
        if node is None:
            return
        resolved_port = port or _first_readable_port(node)
        if not resolved_port:
            return
        c[prop] = {"@path": path}
        spec["bindings"].append(
            {
                "id": uid(c["id"] + prop),
                "componentId": c["id"],
                "propPath": "/" + prop,
                "dataPath": path,
                "source": {
                    "schemeId": manifest["schemeId"],
                    "flowId": node["flowId"],
                    "nodeId": node["uuid"],
                    "portId": resolved_port,
                },
                "valueType": typ,
                "staleAfterMs": 3000,
                "nullable": False,
            }
        )

    kpi_meta: dict[str, dict[str, Any]] = {
        "total": {"label": "累计检测", "value": 0, "unit": "件"},
        "ok": {"label": "合格", "value": 0, "unit": "件", "tone": "good"},
        "ng": {"label": "不合格", "value": 0, "unit": "件", "tone": "bad"},
        "rate": {"label": "合格率", "value": 0, "unit": "%", "precision": 1},
    }
    for i, field in enumerate(("total", "ok", "ng", "rate")):
        c = add("KpiMetricTile", field, kpi_meta[field], (i * 2, 0, 2, 1))
        bind(c, "value", "/statistics/" + field, "number")

    comm = add(
        "CommStatusBadge",
        "comm",
        {"status": "listening", "deviceName": "TCP 服务端", "pendingCount": 0, "lastEventAt": ""},
        (8, 0, 4, 1),
    )
    bind(comm, "status", "/communication/status", "string")
    bind(comm, "pendingCount", "/communication/pending", "number")
    bind(comm, "lastEventAt", "/communication/lastEventAt", "string")

    for i, flow in enumerate(stations[:3]):
        fid = flow["uuid"]
        base = f"/flows/{fid}/latest"
        model["flows"][fid] = {
            "latest": {
                "flowId": fid,
                "frameSeq": 0,
                "frameId": "",
                "imageUrl": "",
                "width": 1024,
                "height": 1024,
                "overlays": [],
                "regionCount": 0,
                "okNg": False,
                "unknown": True,
                "updatedAt": "",
                "runId": "",
                "source": "synthetic",
            }
        }
        node = next(
            (n for n in nodes if n.get("flowId") == fid and n.get("operatorId") == "indusmind.region-display" and _first_readable_port(n)),
            next((n for n in nodes if n.get("flowId") == fid and _first_readable_port(n)), fallback_node),
        )
        image = add(
            "VisionImageView",
            "image/" + fid,
            {
                "frameSeq": 0,
                "frameId": "",
                "imageUrl": "",
                "width": 1024,
                "height": 1024,
                "overlays": [],
                "showSource": "synthetic",
                "alt": flow["name"],
            },
            (i * 4, 1, 4, 3),
        )
        for prop, field, typ in (
            ("frameSeq", "frameSeq", "number"),
            ("frameId", "frameId", "string"),
            ("imageUrl", "imageUrl", "string"),
            ("width", "width", "number"),
            ("height", "height", "number"),
            ("overlays", "overlays", "array"),
            ("showSource", "source", "string"),
        ):
            bind(image, prop, base + "/" + field, typ, node)

        lamp = add("OkNgLamp", "lamp/" + fid, {"value": False, "unknown": True}, (i * 4, 4, 2, 1))
        bind(lamp, "value", base + "/okNg", "boolean", node)
        bind(lamp, "unknown", base + "/unknown", "boolean", node)

        metric = add("KpiMetricTile", "regions/" + fid, {"label": flow["name"] + " · 区域数", "value": 0, "unit": "个"}, (i * 4 + 2, 4, 2, 1))
        bind(metric, "value", base + "/regionCount", "number", node)

    triggers = manifest.get("triggers", [])[:4]
    label_counts = Counter(str(t.get("name", "")) for t in triggers)
    for i, t in enumerate(triggers):
        raw_label = str(t.get("name", "")) or f"触发器 {i + 1}"
        label = f"{raw_label} · {t['uuid'][:8]}" if label_counts[str(t.get("name", ""))] > 1 else raw_label
        c = add(
            "TriggerButton",
            "trigger/" + t["uuid"],
            {
                "label": label,
                "action": {"event": {"name": "trigger.run", "context": {"triggerId": t["uuid"]}}},
                "flowIds": t["targetFlowIds"],
                "confirm": True,
            },
            (i * 3, 5, 3, 1),
        )
        spec["actions"].append(
            {
                "id": uid(c["id"] + "/action"),
                "componentId": c["id"],
                "actionName": "trigger.run",
                "scope": {"flowIds": t["targetFlowIds"], "role": "operator"},
                "confirm": True,
                "cooldownMs": 500,
            }
        )

    chart = add("TrendChart", "trend", {"title": "近 120 次检测", "series": [], "xLabel": "批次", "yLabel": "区域数"}, (0, 6, 4, 2))
    bind(chart, "series", "/statistics/series", "array")

    table = add(
        "InspectionTable",
        "table",
        {
            "columns": [{"key": "id", "label": "批次", "type": "text"}, {"key": "result", "label": "结果", "type": "status"}],
            "rows": [],
            "emptyText": "暂无记录",
            "rowKey": "id",
        },
        (4, 6, 4, 2),
    )
    bind(table, "rows", "/statistics/rows", "array")

    panel = add(
        "ParamControlPanel",
        "parameters",
        {
            "title": "工艺参数 · M3 开放提交",
            "parameters": [],
            "onPropose": {"event": {"name": "param.propose"}},
            "onReset": {"event": {"name": "param.reset", "context": {"scope": "scheme"}}},
            "previewEnabled": True,
        },
        (8, 6, 4, 2),
    )
    spec["actions"].append(
        {
            "id": uid(panel["id"] + "/reset"),
            "componentId": panel["id"],
            "actionName": "param.reset",
            "scope": "scheme",
            "target": {},
        }
    )

    for node in nodes:
        for p in node.get("parameters", []):
            if not p.get("writable") or p.get("type") == "string" or len(panel["parameters"]) >= 12:
                continue
            bid = uid(node["uuid"] + "/" + p["key"])
            model["parameters"][bid] = p["current"]
            pb = {
                "id": bid,
                "componentId": panel["id"],
                "flowId": node["flowId"],
                "nodeId": node["uuid"],
                "parameterKey": p["key"],
                "dataPath": "/parameters/" + bid,
                "valueType": p["type"],
                "role": "operator",
                "apply": p["applies"],
                "previewable": p["previewable"],
                **{k: p[k] for k in ("minimum", "maximum", "step", "enum") if k in p},
            }
            spec["paramBindings"].append(pb)
            panel["parameters"].append(
                {
                    "bindingId": bid,
                    "flowId": node["flowId"],
                    "nodeId": node["uuid"],
                    "key": p["key"],
                    "label": p["label"],
                    "type": p["type"],
                    "value": {"@path": pb["dataPath"]},
                    "readOnly": False,
                    **{k: p[v] for k, v in (("min", "minimum"), ("max", "maximum"), ("step", "step"), ("enum", "enum")) if v in p},
                }
            )

    comm_log = add(
        "InspectionTable",
        "comm-logs",
        {
            "columns": [
                {"key": "id", "label": "时间", "type": "text"},
                {"key": "direction", "label": "方向", "type": "text"},
                {"key": "outcome", "label": "状态", "type": "status"},
                {"key": "text", "label": "报文", "type": "text"},
            ],
            "rows": [],
            "emptyText": "暂无通信日志",
            "rowKey": "id",
        },
        (0, 8, 6, 2),
    )
    bind(comm_log, "rows", "/communication/logs", "array")

    # 12x10 grid leaves (6,8,6,2) open so design-mode drag/resize works immediately.
    root = {"id": "root", "component": "GridLayout", "columns": 12, "rows": 10, "gap": 12, "items": items}
    result = {
        "schemeId": manifest["schemeId"],
        "name": "三工位视觉监控",
        "a2uiDocument": {
            "version": "1.0",
            "createSurface": {"surfaceId": uid("surface"), "catalogId": VISION, "components": [root, *components], "dataModel": model},
        },
        "bindingSpec": spec,
        "expectedSchemeRevision": manifest["schemeRevision"],
        "generator": "rules",
        "templateVersion": "1.0",
        "catalogVersion": CATALOG["version"],
    }
    validate_document(result["a2uiDocument"], spec, manifest)
    return result
