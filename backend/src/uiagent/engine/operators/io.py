from collections.abc import Mapping

from ...state import OperatorResult, RunContext
from ...values import PortValue
from ._base import BaseOperator, _raw
from .text import _decode_literal


class ReceiveDataOperator(BaseOperator):
    operator_id, contract_version = "indusmind.receive-data", 5

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> dict[str, object]:
            source = str(params.get("source", "data-queue"))
            mappings = [item for item in str(params.get("outputs", "out0#0")).split(";") if item]
            if not mappings:
                raise ValueError("outputs must not be empty")
            output_names = [item.split("#", 1)[0] for item in mappings]
            if len(output_names) != len(set(output_names)):
                raise ValueError("outputs must not repeat a port")
            selected_key = str(params.get("key", ""))
            if selected_key and selected_key not in output_names:
                raise ValueError("key must name a declared output")
            output: dict[str, object] = {}
            payload = context.payload
            if source == "data-queue":
                queue_rows = payload.get("queue_rows", {})
                requested_queue = str(params.get("data_queue", ""))
                row = queue_rows.get(requested_queue) if isinstance(queue_rows, Mapping) and requested_queue else payload.get("queue_row", payload.get("value", inputs.get("value")))
                if isinstance(row, Mapping):
                    row = row.get("values", row.get("value"))
                if isinstance(row, (list, tuple)):
                    row = row[0] if row else None
                if row is None:
                    raise ValueError("queue row is unavailable")
                text = str(row).removesuffix("\r\n").removesuffix("\n").removesuffix("\r")
                parts = text.split(str(params.get("split_info", ","))) if params.get("split_info", ",") else [text]
                for item in mappings:
                    port, index_text = item.split("#", 1) if "#" in item else (item, "0")
                    index = int(index_text)
                    if index < 0 or index >= len(parts):
                        raise ValueError("queue column index out of range")
                    output[port] = parts[index]
            elif source == "global-variable":
                variables = payload.get("variables", {})
                if not isinstance(variables, Mapping):
                    raise ValueError("global variable snapshot unavailable")
                for item in mappings:
                    port, name = item.split("#", 1) if "#" in item else (item, item)
                    if name not in variables:
                        raise ValueError(f"unknown global variable {name}")
                    output[port] = str(variables[name])
            elif source == "communication-device":
                fields = payload.get("communication_fields", {})
                if not isinstance(fields, Mapping):
                    raise ValueError("communication payload unavailable")
                for item in mappings:
                    port, field_name = item.split("#", 1) if "#" in item else (item, item)
                    if field_name not in fields:
                        raise ValueError(f"unknown communication field {field_name}")
                    output[port] = str(fields[field_name])
            else:
                raise ValueError("unsupported receive-data source")
            return output

        return self._call(work)


def _finite_escape(text: str) -> str:
    return _decode_literal(text)


class SendDataOperator(BaseOperator):
    operator_id, contract_version = "indusmind.send-data", 4

    def run(self, inputs: Mapping[str, PortValue], params: Mapping[str, object], context: RunContext) -> OperatorResult:
        def work() -> tuple[dict[str, object], tuple[dict[str, object], ...], tuple[dict[str, object], ...]]:
            output_type = str(params.get("output_type", "communication-device"))
            if output_type not in {"communication-device", "data-queue", "global-variable"}:
                raise ValueError("unsupported send-data output_type")
            for key in ("hex_to_hex_send",):
                if params.get(key, False):
                    raise ValueError("UNSUPPORTED_PARAMETER: hex_to_hex_send")
            for key, default in (("function_code", "4"), ("vision_device_type", "0"), ("send_event_rule", "")):
                if str(params.get(key, default)) != default:
                    raise ValueError(f"UNSUPPORTED_PARAMETER: {key}")
            mapping_text = str(params.get("mapping", ""))
            mappings = [item for item in mapping_text.split(";") if item]
            if not mappings and len([value for value in inputs.values() if value is not None]) != 1:
                raise ValueError("mapping is required for multiple inputs")
            selected: list[object] = []
            destinations: set[str] = set()
            if mappings:
                for item in mappings:
                    if "#" not in item:
                        raise ValueError("mapping must be destination#SendDataN")
                    destination, input_name = item.split("#", 1)
                    if not destination or not input_name or destination in destinations:
                        raise ValueError("invalid or duplicate mapping")
                    destinations.add(destination)
                    if input_name not in inputs:
                        raise ValueError("mapping references missing input")
                    selected.append(_raw(inputs[input_name]))
            else:
                selected = [_raw(next(value for value in inputs.values() if value is not None))]
            if params.get("split_enable", False):
                text = str(params.get("split_info", ",")).join(str(value) for value in selected)
            else:
                text = "".join(str(value) for value in selected)
            if params.get("hex_send", False):
                try:
                    raw_bytes = bytes.fromhex(text)
                except ValueError as exc:
                    raise ValueError("invalid hex_send payload") from exc
                text = raw_bytes.decode("latin1")
            else:
                raw_bytes = None
            if params.get("end_enable", False):
                suffix = _finite_escape(str(params.get("end_info", "")))
                if raw_bytes is None:
                    if suffix and not text.endswith(suffix):
                        text += suffix
                elif suffix:
                    suffix_bytes = suffix.encode("utf-8")
                    if not raw_bytes.endswith(suffix_bytes):
                        raw_bytes += suffix_bytes
                        text = raw_bytes.decode("latin1")
            effect: dict[str, object] = {"kind": output_type, "text": text, "bytes_count": len(raw_bytes) if raw_bytes is not None else len(text.encode("utf-8")), "destination": params.get("communication_device", ""), "queue": params.get("data_queue", ""), "global": params.get("global_variable", ""), "runId": str(context.run_id), "statsEpoch": context.stats_epoch, "sourceClientId": context.payload.get("source_client_id")}
            if raw_bytes is not None:
                effect["payload"] = raw_bytes
            return {"sent": True, "text": text, "bytes_count": effect["bytes_count"]}, (effect,), ()

        return self._call(work)


