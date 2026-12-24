from ...values import Region, RegionSet
from ._base import BaseOperator, synthetic_image
from .image import BinarizationOperator, ImageLoadOperator, ToGrayOperator
from .io import ReceiveDataOperator, SendDataOperator
from .logic import (
    LogicOperationOperator,
    ValueConvertOperator,
    VariableCalculationOperator,
)
from .regions import (
    ConnectedComponentsOperator,
    RegionDisplayOperator,
    SelectShapeOperator,
)
from .text import ConditionCheckOperator, FormatTextOperator, StringCompareOperator


class OperatorRegistry:
    def __init__(self) -> None:
        self._operators: dict[tuple[str, int], type[BaseOperator]] = {}

    def register(self, cls: type[BaseOperator]) -> type[BaseOperator]:
        key = (cls.operator_id, cls.contract_version)
        if key in self._operators:
            raise ValueError(f"duplicate operator registration {key}")
        self._operators[key] = cls
        return cls

    def get(self, operator_id: str, version: int) -> BaseOperator:
        cls = self._operators.get((operator_id, version))
        if cls is None:
            raise KeyError(f"unsupported operator {operator_id}@{version}")
        return cls()

    def supported(self, operator_id: str, version: int) -> bool:
        return (operator_id, version) in self._operators

    def ids(self) -> tuple[tuple[str, int], ...]:
        return tuple(sorted(self._operators))


registry = OperatorRegistry()
for _operator_class in (ImageLoadOperator, ToGrayOperator, BinarizationOperator, ConnectedComponentsOperator, SelectShapeOperator, RegionDisplayOperator, ConditionCheckOperator, FormatTextOperator, StringCompareOperator, LogicOperationOperator, ValueConvertOperator, VariableCalculationOperator, ReceiveDataOperator, SendDataOperator):
    registry.register(_operator_class)

__all__ = ["BaseOperator", "OperatorRegistry", "Region", "RegionSet", "registry", "synthetic_image"]
