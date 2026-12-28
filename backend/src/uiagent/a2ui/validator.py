"""看板文档的严格校验：官方校验器不拒绝未知属性、布局越界与卡片重叠，这里补齐。

传入 ``manifest`` 时还会做"活绑定"校验：``/live/...`` 路径指向的节点/端口/队列/全局变量/
趋势必须真实存在，并且目标属性与端口 ``valueType`` 要相容（图像端口绑到 KPI ``value``、
区域端口绑到 ``value`` 等一律报错）。文本与数值之间刻意放宽：``value``/``text`` 接受
``string``/``number``/``integer``/``json``/``boolean``，前端自行格式化。
"""

from __future__ import annotations

import re
from typing import Any

from .catalog import load_catalog_schema

COMPONENT_ID = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
ENVELOPE_PROPS = {"id", "component", "@catalogId", "@accessibility", "@metadata"}
ACTION_WHITELIST = {"flow.run", "stats.reset", "param.reset"}
BINDABLE_PROPS = {"imageId", "imageUrl", "overlays", "rows", "values", "value", "text"}
GRID_COLUMNS = 12
GRID_MAX_ROWS = 24

PORT_KEYS = {"inputs": "inputPorts", "outputs": "outputPorts", "intermediates": "intermediatePorts"}

# 目标属性允许的端口类型；不在表里的属性只做存在性校验。
PROP_TYPES: dict[str, frozenset[str]] = {
    "imageId": frozenset({"image", "gray_image"}),
    "imageUrl": frozenset({"image", "gray_image"}),
    "overlays": frozenset({"image", "gray_image"}),
    "verdict": frozenset({"boolean"}),
    "rows": frozenset({"regions", "json"}),
    "items": frozenset({"regions", "json"}),
    "values": frozenset({"number", "integer", "json"}),
    "value": frozenset({"boolean", "number", "integer", "string", "json"}),
    "text": frozenset({"boolean", "number", "integer", "string", "json"}),
}

LIVE_STATIC_ROOTS = ("communication", "stats", "scheme", "continuous")
GLOBAL_PARAM_KEYS = ("name", "global_variable")


def _schema_components() -> dict[str, Any]:
    return load_catalog_schema().get("components", {})


def _iter_bindings(value: Any, path: str, errors: list[dict[str, Any]]) -> None:
    if isinstance(value, dict):
        if "@path" in value:
            target = value.get("@path")
            if not isinstance(target, str) or not target.startswith("/live/"):
                errors.append(
                    {"code": "BINDING_PATH_INVALID", "path": path, "message": f"绑定路径必须以 /live/ 开头：{target!r}"}
                )
            return
        if "@call" in value:
            errors.append({"code": "FUNCTION_CALL_FORBIDDEN", "path": path, "message": "看板不允许渲染端函数调用"})
            return
        for key, item in value.items():
            _iter_bindings(item, f"{path}.{key}", errors)
    elif isinstance(value, list):
        for index, item in enumerate(value):
            _iter_bindings(item, f"{path}[{index}]", errors)


def _check_layout(component: dict[str, Any], comp_id: str, errors: list[dict[str, Any]]) -> dict[str, int] | None:
    layout = component.get("layout")
    if not isinstance(layout, dict):
        errors.append({"code": "LAYOUT_MISSING", "componentId": comp_id, "message": "展示组件必须声明 layout"})
        return None
    values: dict[str, int] = {}
    for key in ("x", "y", "w", "h"):
        raw = layout.get(key)
        if not isinstance(raw, int) or isinstance(raw, bool):
            errors.append(
                {"code": "LAYOUT_FIELD_INVALID", "componentId": comp_id, "message": f"layout.{key} 必须是整数：{raw!r}"}
            )
            return None
        values[key] = raw
    if not 0 <= values["x"] <= GRID_COLUMNS - 1:
        errors.append(
            {"code": "LAYOUT_OUT_OF_RANGE", "componentId": comp_id, "message": f"layout.x 越界：{values['x']}"}
        )
    if values["w"] < 1 or values["w"] > GRID_COLUMNS:
        errors.append(
            {"code": "LAYOUT_OUT_OF_RANGE", "componentId": comp_id, "message": f"layout.w 越界：{values['w']}"}
        )
    if values["x"] + values["w"] > GRID_COLUMNS:
        errors.append(
            {
                "code": "LAYOUT_OUT_OF_RANGE",
                "componentId": comp_id,
                "message": f"x + w = {values['x'] + values['w']} 超过 {GRID_COLUMNS} 列",
            }
        )
    if values["y"] < 0 or values["h"] < 1 or values["h"] > GRID_MAX_ROWS:
        errors.append(
            {
                "code": "LAYOUT_OUT_OF_RANGE",
                "componentId": comp_id,
                "message": f"layout.y/h 越界：y={values['y']} h={values['h']}",
            }
        )
    return values


def _check_overlap(layouts: dict[str, dict[str, int]], errors: list[dict[str, Any]]) -> None:
    items = sorted(layouts.items(), key=lambda item: (item[1]["y"], item[1]["x"]))
    for i in range(len(items)):
        id_a, a = items[i]
        for j in range(i + 1, len(items)):
            id_b, b = items[j]
            overlap_x = a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"]
            overlap_y = a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]
            if overlap_x and overlap_y:
                errors.append({"code": "LAYOUT_OVERLAP", "componentId": id_a, "message": f"卡片 {id_a} 与 {id_b} 重叠"})


# ------------------------------------------------------------------ 活绑定校验


def _manifest_index(manifest: dict[str, Any]) -> dict[str, Any]:
    nodes: dict[str, dict[tuple[str, str], str]] = {}
    flows: set[str] = set()
    queues: set[str] = set()
    globals_: set[str] = set()
    for flow in manifest.get("flows", []) or []:
        if not isinstance(flow, dict):
            continue
        flow_id = flow.get("id")
        if flow_id:
            flows.add(str(flow_id))
        for node in flow.get("nodes", []) or []:
            if not isinstance(node, dict):
                continue
            node_id = node.get("id")
            if not node_id:
                continue
            ports: dict[tuple[str, str], str] = {}
            for direction, key in PORT_KEYS.items():
                for port in node.get(key, []) or []:
                    if not isinstance(port, dict) or not port.get("id"):
                        continue
                    ports[(direction, str(port["id"]))] = str(port.get("valueType") or "")
            nodes[str(node_id)] = ports
            for param in node.get("params", []) or []:
                if not isinstance(param, dict) or str(param.get("key") or "") not in GLOBAL_PARAM_KEYS:
                    continue
                value = param.get("value")
                if isinstance(value, str) and value.strip():
                    globals_.add(value.strip())
    for queue in manifest.get("queues", []) or []:
        if not isinstance(queue, dict):
            continue
        for key in ("id", "name"):
            value = queue.get(key)
            if value:
                queues.add(str(value))
    for item in manifest.get("globals", []) or []:
        if isinstance(item, dict) and item.get("name"):
            globals_.add(str(item["name"]))
    return {"nodes": nodes, "flows": flows, "queues": queues, "globals": globals_}


def _collect_bindings(value: Any, prop: str, out: list[tuple[str, str]]) -> None:
    if isinstance(value, dict):
        if "@path" in value:
            target = value.get("@path")
            if isinstance(target, str):
                out.append((prop, target))
            return
        for key, item in value.items():
            _collect_bindings(item, key, out)
    elif isinstance(value, list):
        for item in value:
            _collect_bindings(item, prop, out)


def _effective_type(port_type: str, suffix: list[str]) -> str:
    if suffix:
        head = suffix[0]
        if head == "count":
            return "number"
        if head in ("items", "rows"):
            return "regions"
    return port_type


def _check_live_binding(
    comp_id: str, prop: str, target: str, index: dict[str, Any], errors: list[dict[str, Any]]
) -> None:
    segments = [item for item in target.split("/") if item]
    if len(segments) < 2 or segments[0] != "live":
        return
    root = segments[1]

    if root == "nodes":
        if len(segments) < 3:
            errors.append(
                {"code": "BINDING_TARGET_MISSING", "componentId": comp_id, "message": f"绑定路径缺少节点 id：{target}"}
            )
            return
        node_id = segments[2]
        ports = index["nodes"].get(node_id)
        if ports is None:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"绑定路径指向不存在的节点：{node_id}",
                    "path": target,
                }
            )
            return
        if len(segments) >= 4 and segments[3] == "meta":
            return
        if len(segments) < 5:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"绑定路径缺少端口：{target}",
                    "path": target,
                }
            )
            return
        direction, port_id = segments[3], segments[4]
        if direction not in PORT_KEYS:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"绑定路径的方向必须是 inputs/outputs/intermediates：{target}",
                    "path": target,
                }
            )
            return
        if (direction, port_id) not in ports:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"节点 {node_id} 没有 {direction} 端口 {port_id}",
                    "path": target,
                }
            )
            return
        allowed = PROP_TYPES.get(prop)
        if allowed is None:
            return
        port_type = _effective_type(ports[(direction, port_id)], segments[5:])
        if port_type not in allowed:
            errors.append(
                {
                    "code": "BINDING_TYPE_MISMATCH",
                    "componentId": comp_id,
                    "message": (
                        f"属性 {prop} 不能绑定到类型为 {port_type or '未知'} 的端口 "
                        f"{node_id}/{direction}/{port_id}（允许：{sorted(allowed)}）"
                    ),
                    "path": target,
                    "prop": prop,
                    "valueType": port_type,
                }
            )
        return

    if root == "queues":
        if len(segments) < 3 or segments[2] not in index["queues"]:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"绑定路径指向不存在的数据队列：{target}",
                    "path": target,
                }
            )
        return

    if root == "globals":
        if len(segments) < 3 or segments[2] not in index["globals"]:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"绑定路径指向未声明的全局变量：{target}",
                    "path": target,
                }
            )
        return

    if root == "trends":
        key = segments[2] if len(segments) >= 3 else ""
        kind, _, flow_id = key.partition(":")
        if kind not in ("duration", "verdict") or flow_id not in index["flows"]:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"趋势绑定必须形如 /live/trends/(duration|verdict):<流程 id>：{target}",
                    "path": target,
                }
            )
        return

    if root == "trendPoints":
        flow_id = segments[2] if len(segments) >= 3 else ""
        if flow_id not in index["flows"]:
            errors.append(
                {
                    "code": "BINDING_TARGET_MISSING",
                    "componentId": comp_id,
                    "message": f"趋势点绑定指向不存在的流程：{target}",
                    "path": target,
                }
            )
        return

    if root in LIVE_STATIC_ROOTS:
        return

    errors.append(
        {
            "code": "BINDING_PATH_UNKNOWN",
            "componentId": comp_id,
            "message": f"未知的 /live 绑定根：{target}",
            "path": target,
        }
    )


def validate_board(board: dict[str, Any], manifest: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验看板文档，返回 ``{ok, errors, warnings}``（不抛异常）。

    传入 ``manifest`` 时额外校验 ``/live/...`` 绑定目标的存在性与类型相容性。
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    components = board.get("components")
    if not isinstance(components, list) or not components:
        return {"ok": False, "errors": [{"code": "COMPONENTS_EMPTY", "message": "components 不能为空"}], "warnings": []}

    schema = _schema_components()
    live_index = _manifest_index(manifest) if isinstance(manifest, dict) else None
    by_id: dict[str, dict[str, Any]] = {}
    for index, component in enumerate(components):
        if not isinstance(component, dict):
            errors.append({"code": "COMPONENT_INVALID", "path": f"components[{index}]", "message": "组件必须是对象"})
            continue
        comp_id = component.get("id")
        if not isinstance(comp_id, str) or not COMPONENT_ID.match(comp_id):
            errors.append(
                {
                    "code": "COMPONENT_ID_INVALID",
                    "path": f"components[{index}].id",
                    "message": f"组件 id 必须是 UAX#31 标识符：{comp_id!r}",
                }
            )
            continue
        if comp_id in by_id:
            errors.append({"code": "COMPONENT_ID_DUPLICATE", "componentId": comp_id, "message": "组件 id 重复"})
            continue
        by_id[comp_id] = component

        comp_type = component.get("component")
        spec = schema.get(comp_type) if isinstance(comp_type, str) else None
        if spec is None:
            errors.append(
                {
                    "code": "COMPONENT_UNKNOWN",
                    "componentId": comp_id,
                    "message": f"catalog 未定义组件类型：{comp_type!r}",
                }
            )
            continue
        allowed = set(spec.get("properties", {})) | ENVELOPE_PROPS
        for key in component:
            if key not in allowed:
                errors.append(
                    {"code": "PROP_UNKNOWN", "componentId": comp_id, "message": f"组件 {comp_type} 未声明属性 {key}"}
                )
        for required in spec.get("required", []):
            if required not in component:
                errors.append(
                    {
                        "code": "PROP_REQUIRED",
                        "componentId": comp_id,
                        "message": f"组件 {comp_type} 缺少必填属性 {required}",
                    }
                )
        for key, value in component.items():
            if key in BINDABLE_PROPS and not (isinstance(value, dict) and "@path" in value):
                warnings.append(
                    {
                        "code": "LITERAL_VALUE",
                        "componentId": comp_id,
                        "message": f'属性 {key} 使用字面量，实时数据应使用 {{"@path": ...}} 绑定',
                    }
                )
        _iter_bindings(component, f"components[{index}]", errors)
        if live_index is not None:
            collected: list[tuple[str, str]] = []
            for key, value in component.items():
                _collect_bindings(value, key, collected)
            for prop, target in collected:
                _check_live_binding(comp_id, prop, target, live_index, errors)

        if comp_type == "ActionButton":
            action = component.get("action")
            event = action.get("event") if isinstance(action, dict) else None
            name = event.get("name") if isinstance(event, dict) else None
            if name not in ACTION_WHITELIST:
                errors.append(
                    {
                        "code": "ACTION_NOT_ALLOWED",
                        "componentId": comp_id,
                        "message": f"action.event.name 必须在白名单 {sorted(ACTION_WHITELIST)} 内：{name!r}",
                    }
                )

    roots = [comp_id for comp_id in by_id if comp_id == "root"]
    if len(roots) != 1:
        errors.append({"code": "ROOT_MISSING", "message": "必须且只能有一个 id 为 root 的组件"})
    else:
        root = by_id["root"]
        if root.get("component") != "BoardGrid":
            errors.append({"code": "ROOT_TYPE_INVALID", "componentId": "root", "message": "root 必须是 BoardGrid"})
        children = root.get("children")
        if not isinstance(children, list):
            errors.append(
                {"code": "ROOT_CHILDREN_INVALID", "componentId": "root", "message": "BoardGrid.children 必须是 id 数组"}
            )
        else:
            for child in children:
                if child not in by_id:
                    errors.append(
                        {
                            "code": "CHILD_MISSING",
                            "componentId": "root",
                            "message": f"children 引用了不存在的组件 {child!r}",
                        }
                    )
            referenced = set(children)
            for comp_id in by_id:
                if comp_id == "root":
                    continue
                if comp_id not in referenced:
                    errors.append(
                        {
                            "code": "COMPONENT_UNREACHABLE",
                            "componentId": comp_id,
                            "message": "组件未被 root.children 引用",
                        }
                    )

    layouts: dict[str, dict[str, int]] = {}
    for comp_id, component in by_id.items():
        if component.get("component") == "BoardGrid":
            continue
        layout = _check_layout(component, comp_id, errors)
        if layout is not None:
            layouts[comp_id] = layout
    _check_overlap(layouts, errors)

    return {"ok": not errors, "errors": errors, "warnings": warnings}
