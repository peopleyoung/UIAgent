"""算子插件化基础设施：端口/参数契约、注册表、执行上下文与结果类型。

新增算子只需新建一个模块，用 :func:`register_operator` 声明契约并实现
``execute(ctx, inputs, params) -> OperatorResult``，即可自动出现在 Manifest、
参数面板 schema、LLM 上下文与校验器中。
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol


class ValueType(StrEnum):
    IMAGE = "image"
    GRAY_IMAGE = "gray_image"
    REGIONS = "regions"
    NUMBER = "number"
    INTEGER = "integer"
    BOOLEAN = "boolean"
    STRING = "string"
    JSON = "json"


@dataclass(frozen=True)
class PortSpec:
    id: str
    label: str
    value_type: ValueType
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "valueType": self.value_type.value,
            "description": self.description,
        }


@dataclass(frozen=True)
class ParamSpec:
    key: str
    label: str
    type: str  # string | integer | float | boolean | enum
    default: Any = None
    min: float | None = None
    max: float | None = None
    enum_values: tuple[str, ...] = ()
    description: str = ""
    unit: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "type": self.type,
            "default": self.default,
            "min": self.min,
            "max": self.max,
            "enumValues": list(self.enum_values),
            "description": self.description,
            "unit": self.unit,
        }


class OperatorError(Exception):
    """节点级明确错误：携带错误码与可诊断细节，绝不静默返回假 OK。"""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


class QueueService(Protocol):
    def push(self, queue_ref: str, payload: Any) -> dict[str, Any]: ...

    def take(
        self,
        queue_ref: str,
        rows: int,
        timeout_ms: int,
        *,
        run_id: str | None = None,
        node_id: str | None = None,
    ) -> tuple[list[Any], bool]: ...


class GlobalService(Protocol):
    def get(self, name: str, default: Any = None) -> Any: ...

    def set(self, name: str, value: Any) -> None: ...


class TcpService(Protocol):
    def broadcast(self, payload: bytes | str) -> int: ...

    def last_received(self) -> str | None: ...


class CursorService(Protocol):
    def next_index(self, key: str, total: int, loop: bool) -> int: ...


class SourceService(Protocol):
    def resolve(self, node_id: str, recipe_path: str) -> dict[str, Any]: ...


@dataclass
class OperatorServices:
    """运行期服务门面，由 Runtime 注入。"""

    queues: QueueService
    globals: GlobalService
    tcp: TcpService
    cursors: CursorService
    sources: SourceService
    settings: Any

    def extra(self) -> dict[str, Any]:
        return {}


@dataclass
class OperatorContext:
    node_id: str
    flow_id: str
    scheme_id: str
    run_id: str
    node_display_name: str
    services: OperatorServices
    recipe_params: dict[str, Any] = field(default_factory=dict)
    raw_params: dict[str, Any] = field(default_factory=dict)

    @property
    def settings(self) -> Any:
        return self.services.settings


@dataclass
class OperatorResult:
    outputs: dict[str, Any] = field(default_factory=dict)
    intermediates: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    ok_ng: bool | None = None


ExecuteFn = Callable[[OperatorContext, dict[str, Any], dict[str, Any]], OperatorResult]


@dataclass(frozen=True)
class OperatorDef:
    op_id: str
    contract_version: int
    display_name: str
    description: str
    params_schema: tuple[ParamSpec, ...]
    input_ports: tuple[PortSpec, ...]
    output_ports: tuple[PortSpec, ...]
    intermediate_ports: tuple[PortSpec, ...]
    execute: ExecuteFn
    module: str = ""

    def param(self, key: str) -> ParamSpec | None:
        for spec in self.params_schema:
            if spec.key == key:
                return spec
        return None

    def input_port(self, port_id: str) -> PortSpec | None:
        for spec in self.input_ports:
            if spec.id == port_id:
                return spec
        return None

    def output_port(self, port_id: str) -> PortSpec | None:
        for spec in self.output_ports:
            if spec.id == port_id:
                return spec
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "opId": self.op_id,
            "contractVersion": self.contract_version,
            "displayName": self.display_name,
            "description": self.description,
            "paramsSchema": [p.to_dict() for p in self.params_schema],
            "inputPorts": [p.to_dict() for p in self.input_ports],
            "outputPorts": [p.to_dict() for p in self.output_ports],
            "intermediatePorts": [p.to_dict() for p in self.intermediate_ports],
        }


_REGISTRY: dict[str, OperatorDef] = {}
_REGISTRY_LOCK = threading.Lock()


def register_operator(
    *,
    op_id: str,
    contract_version: int,
    display_name: str,
    description: str,
    params_schema: tuple[ParamSpec, ...] = (),
    input_ports: tuple[PortSpec, ...] = (),
    output_ports: tuple[PortSpec, ...] = (),
    intermediate_ports: tuple[PortSpec, ...] = (),
) -> Callable[[ExecuteFn], ExecuteFn]:
    """装饰器：注册一个算子实现。"""

    def decorator(fn: ExecuteFn) -> ExecuteFn:
        definition = OperatorDef(
            op_id=op_id,
            contract_version=contract_version,
            display_name=display_name,
            description=description,
            params_schema=tuple(params_schema),
            input_ports=tuple(input_ports),
            output_ports=tuple(output_ports),
            intermediate_ports=tuple(intermediate_ports),
            execute=fn,
            module=fn.__module__,
        )
        with _REGISTRY_LOCK:
            existing = _REGISTRY.get(op_id)
            if existing is not None and existing.module != definition.module:
                raise RuntimeError(f"算子 {op_id} 已在模块 {existing.module} 注册，不能重复注册")
            _REGISTRY[op_id] = definition
        return fn

    return decorator


def get_operator(op_id: str) -> OperatorDef | None:
    return _REGISTRY.get(op_id)


def list_operators() -> list[OperatorDef]:
    return sorted(_REGISTRY.values(), key=lambda d: d.op_id)


def port_lookup(op_id: str) -> tuple[set[str], set[str]] | None:
    definition = _REGISTRY.get(op_id)
    if definition is None:
        return None
    return ({p.id for p in definition.input_ports}, {p.id for p in definition.output_ports})


def clear_registry_for_tests() -> None:
    with _REGISTRY_LOCK:
        _REGISTRY.clear()
