from __future__ import annotations

import asyncio
from collections.abc import Callable
from copy import deepcopy


class VariableStore:
    def __init__(self, initial: dict[str, object] | None = None) -> None:
        self._initial = deepcopy(initial or {})
        self._values = deepcopy(self._initial)
        self._lock = asyncio.Lock()
        self.epoch = 0

    async def get(self, key: str) -> object:
        async with self._lock:
            return deepcopy(self._values[key])

    async def set(self, key: str, value: object) -> None:
        async with self._lock:
            self._values[key] = deepcopy(value)

    async def update(self, key: str, fn: Callable[[object], object]) -> object:
        async with self._lock:
            self._values[key] = fn(deepcopy(self._values[key]))
            return deepcopy(self._values[key])

    async def set_many(self, values: dict[str, object], expected_epoch: int) -> bool:
        async with self._lock:
            if self.epoch != expected_epoch or any(key not in self._values for key in values):
                return False
            updated = deepcopy(self._values)
            updated.update(deepcopy(values))
            self._values = updated
            return True
    async def reset(self) -> int:
        async with self._lock:
            self.epoch += 1
            self._values = deepcopy(self._initial)
            return self.epoch

    async def snapshot(self) -> dict[str, object]:
        async with self._lock:
            return deepcopy(self._values)
