"""通信类算子：send-data / receive-data。

端口与参数名与 `.improject` 配方保持一致（``SendData1``、``out0``/``out1``、
``mapping``、``outputs`` 等），未实现的配方字段一律显式告警，不静默忽略。
"""

from __future__ import annotations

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
from .logic import render_scalar

_DISPLAY_PARAMS = (
    ParamSpec("font_size", "字号", "float", 250.0),
    ParamSpec("opacity", "不透明度", "float", 1.0, min=0, max=1),
    ParamSpec("ok_color", "OK 颜色", "string", "102,255,0"),
    ParamSpec("ng_color", "NG 颜色", "string", "255,0,0"),
    ParamSpec("text_x", "文本 X", "float", 0.0),
    ParamSpec("text_y", "文本 Y", "float", 0.0),
)

_SEND_PARAMS = (
    ParamSpec(
        "output_type",
        "输出目标",
        "enum",
        "data-queue",
        enum_values=("data-queue", "communication-device", "global-variable"),
    ),
    ParamSpec("data_queue", "数据队列", "string", "", description="队列名或队列 id。"),
    ParamSpec("communication_device", "通信设备", "string", "", description="设备 id。"),
    ParamSpec("global_variable", "全局变量", "string", "", description="global-variable 模式写入的变量名。"),
    ParamSpec("mapping", "映射", "string", "", description="目标键#输入端口，多条用 ; 分隔。"),
    ParamSpec("key", "键", "string", "", description="保留字段。"),
    ParamSpec("end_enable", "启用结束符", "boolean", False),
    ParamSpec("end_info", "结束符", "string", ""),
    ParamSpec("hex_send", "十六进制发送", "boolean", False),
    ParamSpec("hex_to_hex_send", "十六进制转十六进制发送", "boolean", False),
    ParamSpec("split_enable", "启用拆分", "boolean", False),
    ParamSpec("split_info", "拆分符", "string", ","),
    ParamSpec("function_code", "功能码", "integer", 4),
    ParamSpec("vision_device_type", "视觉设备类型", "integer", 0),
    ParamSpec("send_event_id", "发送事件 id", "string", "0"),
    ParamSpec("send_event_rule", "发送事件规则", "string", ""),
    ParamSpec("result_text", "结果文本", "string", "发送数据:{结果}"),
) + _DISPLAY_PARAMS


def parse_pairs(raw: str) -> list[tuple[str, str]]:
    """解析 ``key#value`` 形式的映射串，条目之间用 ``;`` 分隔。"""
    pairs: list[tuple[str, str]] = []
    for chunk in str(raw).split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        if "#" not in chunk:
            raise OperatorError(
                "PARAM_INVALID", f"映射条目应为目标键#来源：{chunk!r}", {"param": "mapping", "entry": chunk}
            )
        left, right = chunk.split("#", 1)
        pairs.append((left.strip(), right.strip()))
    return pairs


@register_operator(
    op_id="indusmind.send-data",
    contract_version=4,
    display_name="发送数据",
    description="把输入端口数据写入数据队列、广播到通信设备或写入全局变量。",
    params_schema=_SEND_PARAMS,
    input_ports=(PortSpec("SendData1", "发送数据", ValueType.STRING, "待发送的数据"),),
    output_ports=(),
    intermediate_ports=(
        PortSpec("sent", "发送结果", ValueType.JSON, "目标、载荷与接收方数量"),
        PortSpec("result_text", "结果文本", ValueType.STRING, "按 result_text 模板渲染的文本"),
    ),
)
def send_data(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    output_type = params.get("output_type", "data-queue")
    warnings: list[str] = []
    if str(params.get("send_event_id", "0")) not in ("", "0"):
        warnings.append("send_event_id 未在 M1 实现，本次按直接文本发送")
    if params.get("split_enable"):
        warnings.append("split_enable 未在 M1 实现，载荷按整体发送")
    if params.get("hex_to_hex_send"):
        warnings.append("hex_to_hex_send 未在 M1 实现")

    pairs = parse_pairs(params.get("mapping", ""))
    if pairs:
        resolved: list[tuple[str, str]] = []
        for target_key, source in pairs:
            if source in inputs:
                value = inputs[source]
            elif source in ctx.recipe_params:
                value = ctx.recipe_params[source]
            else:
                raise OperatorError(
                    "INPUT_MISSING",
                    f"映射引用的来源 {source} 没有值",
                    {"mapping": params.get("mapping"), "source": source},
                )
            resolved.append((target_key, render_scalar(value)))
    else:
        values = [render_scalar(v) for v in inputs.values() if v is not None]
        if not values:
            raise OperatorError("INPUT_MISSING", "send-data 没有任何输入值", {"ports": list(inputs)})
        resolved = [("", values[0])] if len(values) == 1 else [(f"out{i}", v) for i, v in enumerate(values)]

    sent: dict[str, Any] = {"outputType": output_type}

    if output_type == "data-queue":
        queue_ref = str(params.get("data_queue", "")).strip()
        if not queue_ref:
            raise OperatorError("PARAM_INVALID", "data-queue 模式必须指定 data_queue", {"param": "data_queue"})
        row = {key or f"col{i}": value for i, (key, value) in enumerate(resolved)}
        info = ctx.services.queues.push(queue_ref, row)
        sent.update({"queue": queue_ref, "row": row, **info})
    elif output_type == "communication-device":
        device = str(params.get("communication_device", "")).strip()
        if not device:
            raise OperatorError(
                "PARAM_INVALID",
                "communication-device 模式必须指定 communication_device",
                {"param": "communication_device"},
            )
        if len(resolved) == 1:
            text = resolved[0][1]
        else:
            separator = str(params.get("split_info", ",")) or ","
            text = separator.join(f"{key}:{value}" for key, value in resolved)
        end_info = str(params.get("end_info", ""))
        if params.get("end_enable") and end_info and not text.endswith(end_info):
            text = text + end_info
        if params.get("hex_send"):
            try:
                payload = bytes.fromhex(text.strip())
            except ValueError:
                warnings.append("hex_send 开启但载荷不是十六进制串，按 UTF-8 文本发送")
                payload = text.encode("utf-8")
        else:
            payload = text.encode("utf-8")
        recipients = ctx.services.tcp.broadcast(payload)
        sent.update({"device": device, "text": text, "bytes": len(payload), "recipients": recipients})
    elif output_type == "global-variable":
        name = str(params.get("global_variable", "")).strip() or (resolved[0][0] if resolved else "")
        if not name:
            raise OperatorError(
                "PARAM_INVALID", "global-variable 模式必须指定 global_variable", {"param": "global_variable"}
            )
        raw_value = resolved[0][1]
        parsed: Any = raw_value
        try:
            parsed = int(raw_value)
        except ValueError:
            try:
                parsed = float(raw_value)
            except ValueError:
                parsed = raw_value
        ctx.services.globals.set(name, parsed)
        sent.update({"variable": name, "value": parsed})
    else:  # pragma: no cover - enum 已约束
        raise OperatorError(
            "PARAM_INVALID", f"未知输出目标：{output_type}", {"param": "output_type", "value": output_type}
        )

    template = str(params.get("result_text", "发送数据:{结果}"))
    result_text = template.replace("{结果}", sent.get("text") or str(sent.get("value", sent.get("row", ""))))
    return OperatorResult(intermediates={"sent": sent, "result_text": result_text}, warnings=warnings)


_RECEIVE_PARAMS = (
    ParamSpec(
        "source",
        "数据来源",
        "enum",
        "data-queue",
        enum_values=("data-queue", "global-variable", "communication-device"),
    ),
    ParamSpec("data_queue", "数据队列", "string", ""),
    ParamSpec("global_variable", "全局变量", "string", ""),
    ParamSpec("communication_device", "通信设备", "string", ""),
    ParamSpec("key", "键", "string", ""),
    ParamSpec("outputs", "输出映射", "string", "", description="out0#来源，多条用 ; 分隔。"),
    ParamSpec("row_num", "取行数", "integer", 1, min=1, max=256),
    ParamSpec("split_info", "拆分符", "string", ","),
)


@register_operator(
    op_id="indusmind.receive-data",
    contract_version=5,
    display_name="接收数据",
    description="从数据队列、全局变量或通信设备读取数据并按映射拆分到输出端口。",
    params_schema=_RECEIVE_PARAMS,
    input_ports=(),
    output_ports=(
        PortSpec("out0", "输出 0", ValueType.STRING, "映射的第一个输出"),
        PortSpec("out1", "输出 1", ValueType.STRING, "映射的第二个输出"),
        PortSpec("out2", "输出 2", ValueType.STRING, "映射的第三个输出"),
        PortSpec("out3", "输出 3", ValueType.STRING, "映射的第四个输出"),
        PortSpec("rows", "全部行", ValueType.JSON, "row_num 大于 1 时给出取到的全部行（按入队顺序）"),
    ),
    intermediate_ports=(PortSpec("received", "接收结果", ValueType.JSON, "原始行、拆分字段与来源"),),
)
def receive_data(ctx: OperatorContext, inputs: dict[str, Any], params: dict[str, Any]) -> OperatorResult:
    source = params.get("source", "data-queue")
    pairs = parse_pairs(params.get("outputs", ""))
    if not pairs:
        raise OperatorError("PARAM_INVALID", "outputs 映射为空", {"param": "outputs"})
    warnings: list[str] = []
    separator = str(params.get("split_info", ",")) or ","

    outputs: dict[str, Any] = {}
    received: dict[str, Any] = {"source": source}

    if source == "data-queue":
        queue_ref = str(params.get("data_queue", "")).strip()
        if not queue_ref:
            raise OperatorError("PARAM_INVALID", "data-queue 模式必须指定 data_queue", {"param": "data_queue"})
        row_num = max(1, int(params.get("row_num", 1)))
        rows, ok = ctx.services.queues.take(
            queue_ref,
            row_num,
            int(ctx.settings.queue_receive_timeout_ms),
            run_id=ctx.run_id,
            node_id=ctx.node_id,
        )
        if not ok or not rows:
            warnings.append(f"数据队列 {queue_ref} 在超时时间内没有数据")
            return OperatorResult(
                outputs={}, intermediates={"received": {**received, "queue": queue_ref, "rows": 0}}, warnings=warnings
            )
        # 只取 row_num 行且全部对外可见：单行时 out0..out3 取最后一行（与旧配方兼容），
        # 多行时额外把全部行放到 rows 端口，绝不出现“取多行只留一行”的丢行。
        row = rows[-1]
        if isinstance(row, dict):
            text = separator.join(render_scalar(v) for v in row.values())
        else:
            text = render_scalar(row)
        fields = text.split(separator) if separator else [text]
        received.update({"queue": queue_ref, "rows": len(rows), "allRows": list(rows), "text": text, "fields": fields})
        if row_num > 1:
            outputs["rows"] = list(rows)
        for port, ref in pairs:
            try:
                index = int(ref)
            except ValueError as exc:
                raise OperatorError(
                    "PARAM_INVALID",
                    f"data-queue 模式的映射来源必须是字段序号：{ref!r}",
                    {"param": "outputs", "entry": f"{port}#{ref}"},
                ) from exc
            if index < 0 or index >= len(fields):
                warnings.append(f"字段序号 {index} 超出范围（共 {len(fields)} 个字段），{port} 无值")
                continue
            outputs[port] = fields[index]
    elif source == "global-variable":
        received["variables"] = {}
        for port, ref in pairs:
            global_value = ctx.services.globals.get(ref)
            received["variables"][ref] = global_value
            if global_value is None:
                warnings.append(f"全局变量 {ref} 不存在，{port} 无值")
                continue
            outputs[port] = global_value
    elif source == "communication-device":
        last_text = ctx.services.tcp.last_received()
        if last_text is None:
            warnings.append("通信设备尚未收到任何数据")
            return OperatorResult(outputs={}, intermediates={"received": received}, warnings=warnings)
        fields = last_text.split(separator) if separator else [last_text]
        received.update({"text": last_text, "fields": fields})
        for port, ref in pairs:
            try:
                index = int(ref)
            except ValueError as exc:
                raise OperatorError(
                    "PARAM_INVALID",
                    f"communication-device 模式的映射来源必须是字段序号：{ref!r}",
                    {"param": "outputs", "entry": f"{port}#{ref}"},
                ) from exc
            if index < 0 or index >= len(fields):
                warnings.append(f"字段序号 {index} 超出范围（共 {len(fields)} 个字段），{port} 无值")
                continue
            outputs[port] = fields[index]
    else:  # pragma: no cover - enum 已约束
        raise OperatorError("PARAM_INVALID", f"未知数据来源：{source}", {"param": "source", "value": source})

    return OperatorResult(outputs=outputs, intermediates={"received": received}, warnings=warnings)
