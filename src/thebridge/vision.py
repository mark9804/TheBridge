from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from thebridge_core.contracts import Frame, Rect


@dataclass(frozen=True, slots=True)
class TextBox:
    text: str
    box: Rect
    confidence: float


class TextOcrService(Protocol):
    async def read(self, frame: Frame) -> tuple[TextBox, ...]: ...


@runtime_checkable
class AppRestartableDevice(Protocol):
    async def restart_app(self, package: str) -> None: ...
