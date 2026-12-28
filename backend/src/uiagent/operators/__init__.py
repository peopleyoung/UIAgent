"""算子插件包：导入即完成注册，并 re-export 注册表基础设施。"""

from . import comm, logic, vision  # noqa: F401,E402  (导入即注册算子)
from .base import (  # noqa: F401
    OperatorContext,
    OperatorDef,
    OperatorError,
    OperatorResult,
    OperatorServices,
    ParamSpec,
    PortSpec,
    ValueType,
    clear_registry_for_tests,
    get_operator,
    list_operators,
    port_lookup,
    register_operator,
)

__all__ = [
    "OperatorContext",
    "OperatorDef",
    "OperatorError",
    "OperatorResult",
    "OperatorServices",
    "ParamSpec",
    "PortSpec",
    "ValueType",
    "clear_registry_for_tests",
    "comm",
    "get_operator",
    "list_operators",
    "logic",
    "port_lookup",
    "register_operator",
    "vision",
]
