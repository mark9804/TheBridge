from __future__ import annotations

import asyncio
from collections.abc import Sequence
from contextlib import ExitStack, suppress
from pathlib import Path

import numpy as np
from numpy.typing import NDArray
from PIL import Image
from pydantic import TypeAdapter
from thebridge_core.artifacts import ArtifactStore
from thebridge_core.contracts import DeviceService, Frame, Point
from thebridge_core.dsl import TaskCatalog, load_task
from thebridge_core.events import Event, EventBus
from thebridge_core.plugins import PluginHost
from thebridge_core.runner import RunResult, StateRunner

from thebridge.vision import AppRestartableDevice

DEFAULT_PLUGINS = (
    "builtin.android-adb",
    "builtin.macos-vision",
    "builtin.text-locator",
    "builtin.azurlane-cn",
    "builtin.azurlane-map-input",
)

_PLUGIN_CONFIGS_ADAPTER = TypeAdapter(dict[str, dict[str, object]])
_TASK_PARAMS_ADAPTER = TypeAdapter(dict[str, object])


def _save_bgr_png(image: NDArray[np.uint8], path: Path) -> None:
    Image.fromarray(image[:, :, ::-1]).save(path)


class RecordingDevice:
    def __init__(self, device: DeviceService, directory: Path, events: EventBus) -> None:
        self.device = device
        self.directory = directory
        self.events = events

    async def screenshot(self) -> Frame:
        frame = await self.device.screenshot()
        path = self.directory / f"{frame.id:06d}.png"
        await asyncio.to_thread(_save_bgr_png, frame.image, path)
        self.events.emit(
            "bridge.frame.captured",
            "trace",
            {"frame_id": frame.id, "path": str(path), "width": frame.width, "height": frame.height},
        )
        return frame

    async def tap(self, point: Point) -> None:
        await self.device.tap(point)

    async def swipe(self, start: Point, end: Point, duration_ms: int = 600) -> None:
        await self.device.swipe(start, end, duration_ms)

    async def back(self) -> None:
        await self.device.back()


async def run_task(
    path: Path,
    *,
    serial: str | None = None,
    config_path: Path | None = None,
    params_path: Path | None = None,
    timeout_seconds: float = 180,
    trace_dir: Path | None = None,
    plugins: Sequence[str] = DEFAULT_PLUGINS,
    restart_app: str | None = None,
) -> RunResult:
    if timeout_seconds <= 0:
        raise ValueError("timeout must be positive")
    task = load_task(path)

    configs: dict[str, dict[str, object]] = {}
    if config_path is not None:
        configs = _PLUGIN_CONFIGS_ADAPTER.validate_json(config_path.read_text("utf-8"))
    if serial is not None:
        configs.setdefault("builtin.android-adb", {})["serial"] = serial

    task_params: dict[str, object] = dict(task.parameters)
    if params_path is not None:
        overrides = _TASK_PARAMS_ADAPTER.validate_json(params_path.read_text("utf-8"))
        base_locators = task_params.get("locators")
        override_locators = overrides.get("locators")
        task_params |= overrides
        if isinstance(base_locators, dict) and isinstance(override_locators, dict):
            task_params["locators"] = base_locators | override_locators

    events = EventBus()
    artifacts = ArtifactStore()
    host = PluginHost(TaskCatalog(), artifacts, events)
    host.discover(configs)

    with ExitStack() as stack:
        event_log = None
        if trace_dir is not None:
            trace_dir.mkdir(parents=True, exist_ok=True)
            event_log = stack.enter_context(
                (trace_dir / "events.jsonl").open("x", encoding="utf-8")
            )

        def write_event(event: Event) -> None:
            line = event.model_dump_json()
            print(line, flush=True)
            if event_log is not None:
                event_log.write(line + "\n")
                event_log.flush()

        async with events.subscribe() as queue:

            async def report_events() -> None:
                while True:
                    write_event(await queue.get())

            reporter = asyncio.create_task(report_events())
            try:
                await host.start(set(plugins))
                required_services = set(task.requires) | {"android.device@1", task.locator}
                missing_services = required_services - host.services.keys()
                if missing_services:
                    raise RuntimeError(
                        f"missing task services: {', '.join(sorted(missing_services))}"
                    )
                missing_artifacts = artifacts.missing(task.artifacts)
                if missing_artifacts:
                    raise RuntimeError(f"missing task artifacts: {', '.join(missing_artifacts)}")
                device = host.services["android.device@1"]
                if restart_app is not None:
                    if not isinstance(device, AppRestartableDevice):
                        raise RuntimeError("--restart-app requires a device supporting app restart")
                    await device.restart_app(restart_app)
                if trace_dir is not None:
                    device = RecordingDevice(device, trace_dir, events)
                locator = host.services[task.locator].create(task_params, host.services)
                return await StateRunner(events).run(task, device, locator, timeout_seconds)
            finally:
                try:
                    await host.stop()
                finally:
                    reporter.cancel()
                    with suppress(asyncio.CancelledError):
                        await reporter
                    while not queue.empty():
                        write_event(queue.get_nowait())
