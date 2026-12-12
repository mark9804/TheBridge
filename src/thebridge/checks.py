from __future__ import annotations

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from PIL import Image
from pydantic import BaseModel
from thebridge_core.artifacts import ArtifactRequirement, ArtifactStore
from thebridge_core.contracts import Frame, Match, Point, Rect
from thebridge_core.dsl import TaskCatalog, TaskSpec, load_task, parse_task
from thebridge_core.events import EventBus
from thebridge_core.plugins import PluginContext, PluginHost, PluginSpec
from thebridge_core.runner import StateRunner

from thebridge.builtin.android_adb.plugin import AdbDevice
from thebridge.builtin.text_locator.plugin import parse_text_rules
from thebridge.execution import RecordingDevice
from thebridge.vision import AppRestartableDevice

EXPECTED_PLUGINS = {
    "builtin.android-adb",
    "builtin.macos-vision",
    "builtin.text-locator",
    "builtin.azurlane-cn",
    "builtin.azurlane-map-input",
}
EXPECTED_AZURLANE_LOCATORS = {
    "azurlane-cn.academy-locator@1",
    "azurlane-cn.campaign-locator@1",
    "azurlane-cn.commission-locator@1",
    "azurlane-cn.exercise-locator@1",
    "azurlane-cn.opsi-locator@1",
    "azurlane-cn.rewards-locator@1",
    "azurlane-cn.event-locator@1",
    "azurlane-cn.story-locator@1",
}


class _FakeDevice:
    def __init__(self, shape: tuple[int, int] = (8, 12)) -> None:
        self.frame_id = 0
        self.shape = shape
        self.taps: list[Point] = []
        self.swipes: list[tuple[Point, Point, int]] = []
        self.backs = 0

    async def screenshot(self) -> Frame:
        self.frame_id += 1
        pixels = np.zeros((*self.shape, 3), dtype=np.uint8)
        pixels[0, 0] = (11, 22, 33)
        return Frame(self.frame_id, pixels)

    async def tap(self, point: Point) -> None:
        self.taps.append(point)

    async def swipe(self, start: Point, end: Point, duration_ms: int = 600) -> None:
        self.swipes.append((start, end, duration_ms))

    async def back(self) -> None:
        self.backs += 1


class _FakeLocator:
    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        visible = {
            1: {"self.start", "self.button"},
            2: {"self.done"},
        }
        if locator_id not in visible.get(frame.id, set()):
            return None
        return Match(frame.id, Rect(0, 0, 4, 4), 1.0)


async def _check_catalog_and_schemas() -> None:
    events = EventBus()
    tasks = TaskCatalog()
    host = PluginHost(tasks, ArtifactStore(), events)
    host.discover()
    assert set(host.plugins) >= EXPECTED_PLUGINS

    await host.start({"builtin.azurlane-cn"})
    assert set(host.services) >= EXPECTED_AZURLANE_LOCATORS
    registered_ids = {task.id for task in tasks.all()}
    assert "azurlane-cn.commission.collect-and-dispatch" not in registered_ids

    try:
        await host.start({"builtin.azurlane-cn"})
    except RuntimeError as exc:
        assert "already started" in str(exc)
    else:
        raise AssertionError("started host unexpectedly restarted")
    assert set(host.services) >= EXPECTED_AZURLANE_LOCATORS

    tasks_dir = Path(__file__).resolve().parent / "builtin" / "azurlane_cn" / "tasks"
    yaml_files = sorted(tasks_dir.glob("*.yaml"))
    assert len(yaml_files) == 22
    loaded_tasks = [load_task(path) for path in yaml_files]
    assert {task.id for task in loaded_tasks} == registered_ids
    for task in loaded_tasks:
        parse_text_rules(task.parameters.get("locators", {}))

    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "task.schema.json"
    if schema_path.is_file():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        generated = TaskSpec.model_json_schema()
        assert set(schema["properties"]) == set(generated["properties"])
        assert "locator" in schema["properties"]
        assert set(schema["required"]) == set(generated["required"])
        assert (
            schema["$defs"]["TransitionSpec"]["properties"]["action"]["enum"]
            == generated["$defs"]["TransitionSpec"]["properties"]["action"]["enum"]
        )

    await host.stop()
    assert not host.services and not tasks.all()


def _check_artifacts_and_events() -> None:
    store = ArtifactStore()
    expected = Path.home() / "demo" / "model.bin"
    assert (
        store.resolve(ArtifactRequirement(id="home.tilde", uri="file://~/demo/model.bin"))
        == expected
    )
    assert (
        store.resolve(ArtifactRequirement(id="home.slash-tilde", uri="file:///~/demo/model.bin"))
        == expected
    )
    with TemporaryDirectory(prefix="thebridge-artifact-check-") as directory:
        req = ArtifactRequirement(
            id="local.tmp",
            uri=Path(directory).as_uri(),
            required_paths=("ready.txt",),
        )
        assert store.missing((req,)) == ["local.tmp:ready.txt"]
        (Path(directory) / "ready.txt").write_text("ok", encoding="utf-8")
        assert store.missing((req,)) == []

    try:
        EventBus(history_size=0)
    except ValueError:
        pass
    else:
        raise AssertionError("EventBus accepted non-positive history_size")


async def _check_runner_and_devices() -> None:
    task = parse_task(
        {
            "version": 1,
            "id": "self-check",
            "title": "self-check",
            "entry": "start",
            "states": {
                "start": {
                    "expect": "self.start",
                    "transitions": [
                        {"locate": "self.button", "action": "tap_match", "next": "done"}
                    ],
                },
                "done": {"expect": "self.done", "terminal": True},
            },
        }
    )

    events = EventBus()
    device = _FakeDevice()
    with TemporaryDirectory(prefix="thebridge-check-") as directory:
        recording = RecordingDevice(device, Path(directory), events)
        result = await StateRunner(events).run(task, recording, _FakeLocator(), timeout_seconds=1)
        with Image.open(Path(directory) / "000001.png") as image:
            assert image.size == (12, 8) and image.getpixel((0, 0)) == (33, 22, 11)
        assert (Path(directory) / "000002.png").is_file()
        await recording.back()
        assert device.backs == 1
    assert result.final_state == "done" and device.taps == [Point(2, 2)]
    entered = [event for event in events.snapshot() if event.kind == "bridge.state.entered"]
    assert [event.payload["state"] for event in entered] == ["start", "done"]

    back_task = task.model_dump(by_alias=True)
    back_task["states"]["start"]["transitions"][0]["action"] = "back"
    back_device = _FakeDevice()
    await StateRunner(EventBus()).run(
        parse_task(back_task), back_device, _FakeLocator(), timeout_seconds=1
    )
    assert back_device.backs == 1 and back_device.taps == []

    observe_task = task.model_dump(by_alias=True)
    observe_task["states"]["start"]["transitions"][0]["action"] = "observe"
    observe_device = _FakeDevice()
    observed = await StateRunner(EventBus()).run(
        parse_task(observe_task), observe_device, _FakeLocator(), timeout_seconds=1
    )
    assert observed.final_state == "done" and observed.steps == 1
    assert observe_device.frame_id == 2
    assert observe_device.taps == [] and observe_device.backs == 0

    # Verify same-frame reuse when transition.locate == state.expect.
    reuse_task = parse_task(
        {
            "version": 1,
            "id": "self-reuse",
            "title": "self-reuse",
            "entry": "start",
            "states": {
                "start": {
                    "expect": "self.same",
                    "transitions": [{"locate": "self.same", "action": "tap_match", "next": "done"}],
                },
                "done": {"expect": "self.done", "terminal": True},
            },
        }
    )

    class CountingLocator:
        def __init__(self) -> None:
            self.calls: list[tuple[int, str]] = []

        async def locate(self, frame: Frame, locator_id: str) -> Match | None:
            self.calls.append((frame.id, locator_id))
            if (frame.id == 1 and locator_id == "self.same") or (
                frame.id == 2 and locator_id == "self.done"
            ):
                return Match(frame.id, Rect(0, 0, 4, 4), 1.0)
            return None

    counting = CountingLocator()
    reuse_device = _FakeDevice()
    reused = await StateRunner(EventBus()).run(
        reuse_task, reuse_device, counting, timeout_seconds=1
    )
    assert reused.final_state == "done" and reuse_device.taps == [Point(2, 2)]
    assert counting.calls == [(1, "self.same"), (2, "self.done")]

    class SwipeLocator(_FakeLocator):
        async def locate(self, frame: Frame, locator_id: str) -> Match | None:
            if await super().locate(frame, locator_id) is None:
                return None
            return Match(frame.id, Rect(250, 900, 2950, 1500))

    for action, start, end in (
        ("swipe_left", Point(2949, 1200), Point(250, 1200)),
        ("swipe_right", Point(250, 1200), Point(2949, 1200)),
    ):
        swipe_task = task.model_dump(by_alias=True)
        swipe_task["states"]["start"]["transitions"][0]["action"] = action
        swipe_device = _FakeDevice((2136, 3200))
        with TemporaryDirectory(prefix="thebridge-swipe-check-") as directory:
            recording = RecordingDevice(swipe_device, Path(directory), EventBus())
            swiped = await StateRunner(EventBus()).run(
                parse_task(swipe_task), recording, SwipeLocator(), timeout_seconds=5
            )
            with Image.open(Path(directory) / "000002.png") as image:
                assert image.size == (3200, 2136)
        assert swiped.final_state == "done" and swiped.steps == 1
        assert swipe_device.swipes == [(start, end, 600)]
        assert swipe_device.taps == [] and swipe_device.backs == 0

    class FakeAdb(AdbDevice):
        async def _run(self, *args: str) -> bytes:
            self.command = args
            return b""

    adb = FakeAdb("adb", "offline-check", 1)
    assert isinstance(adb, AppRestartableDevice)
    await adb.swipe(Point(2949, 1200), Point(250, 1200))
    assert adb.command == ("shell", "input", "swipe", "2949", "1200", "250", "1200", "600")
    await adb.swipe(Point(250, 1200), Point(2949, 1200), 750)
    assert adb.command == ("shell", "input", "swipe", "250", "1200", "2949", "1200", "750")

    class HangingDevice(_FakeDevice):
        async def screenshot(self) -> Frame:
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

    try:
        await StateRunner(events).run(task, HangingDevice(), _FakeLocator(), timeout_seconds=0.01)
    except TimeoutError as exc:
        assert str(exc) == "task timed out in state start"
    else:
        raise AssertionError("runner timeout did not interrupt screenshot")


async def _check_plugin_host_edge_cases() -> None:
    class CheckConfig(BaseModel):
        pass

    class StrictConfig(BaseModel):
        token: str

    class HealthyPlugin:
        spec = PluginSpec(id="self-check.healthy", version="1", provides=("self.base@1",))
        config_model = CheckConfig

        def __init__(self) -> None:
            self.deactivated = False

        async def activate(self, context: PluginContext, config: BaseModel) -> None:
            context.provide("self.base@1", object())

        async def deactivate(self) -> None:
            self.deactivated = True

    class FailingPlugin:
        spec = PluginSpec(
            id="self-check.failure",
            version="1",
            requires=("self.base@1",),
            provides=("self.service@1",),
        )
        config_model = CheckConfig

        def __init__(self) -> None:
            self.deactivated = False

        async def activate(self, context: PluginContext, config: BaseModel) -> None:
            context.require("self.base@1")
            context.provide("self.service@1", object())
            raise RuntimeError("activation failed")

        async def deactivate(self) -> None:
            self.deactivated = True

    class StrictUnselectedPlugin:
        spec = PluginSpec(id="self-check.strict", version="1")
        config_model = StrictConfig

        async def activate(self, context: PluginContext, config: BaseModel) -> None:
            return None

        async def deactivate(self) -> None:
            return None

    class ProviderA:
        spec = PluginSpec(id="self-check.a", version="1", provides=("self.dup@1",))
        config_model = CheckConfig

        async def activate(self, context: PluginContext, config: BaseModel) -> None:
            context.provide("self.dup@1", object())

        async def deactivate(self) -> None:
            return None

    class ProviderB(ProviderA):
        spec = PluginSpec(id="self-check.b", version="1", provides=("self.dup@1",))

    class ConsumerPlugin:
        spec = PluginSpec(id="self-check.consumer", version="1", requires=("self.dup@1",))
        config_model = CheckConfig

        async def activate(self, context: PluginContext, config: BaseModel) -> None:
            context.require("self.dup@1")

        async def deactivate(self) -> None:
            return None

    healthy = HealthyPlugin()
    failing = FailingPlugin()
    failing_host = PluginHost(TaskCatalog(), ArtifactStore(), EventBus())
    failing_host.register(healthy)
    failing_host.register(failing)
    failing_host.register(StrictUnselectedPlugin())
    try:
        await failing_host.start({failing.spec.id})
    except RuntimeError as exc:
        assert str(exc) == "activation failed"
    else:
        raise AssertionError("failing plugin unexpectedly activated")
    # Failed activate() must not call deactivate() on the half-initialized plugin,
    # while partial registrations are reclaimed and already-active dependencies roll back.
    assert not failing.deactivated
    assert healthy.deactivated
    assert "self.service@1" not in failing_host.services
    assert "self.base@1" not in failing_host.services

    ambiguous_host = PluginHost(TaskCatalog(), ArtifactStore(), EventBus())
    ambiguous_host.register(ProviderA())
    ambiguous_host.register(ProviderB())
    ambiguous_host.register(ConsumerPlugin())
    try:
        await ambiguous_host.start({"self-check.consumer"})
    except ValueError as exc:
        assert "ambiguous service provider" in str(exc)
    else:
        raise AssertionError("ambiguous provider unexpectedly selected")


async def run_checks() -> None:
    _check_artifacts_and_events()
    await _check_catalog_and_schemas()
    await _check_runner_and_devices()
    await _check_plugin_host_edge_cases()

    from thebridge.builtin.azurlane_cn.academy_locator import check_academy_locator
    from thebridge.builtin.azurlane_cn.battlefield import check_battlefield
    from thebridge.builtin.azurlane_cn.campaign import check_campaign
    from thebridge.builtin.azurlane_cn.commission_locator import check_commission_locator
    from thebridge.builtin.azurlane_cn.event_locator import check_event
    from thebridge.builtin.azurlane_cn.exercise import check_exercise
    from thebridge.builtin.azurlane_cn.exercise_locator import check_exercise_locator
    from thebridge.builtin.azurlane_cn.map_observation import check_map_observation
    from thebridge.builtin.azurlane_cn.opsi_locator import check_opsi_navigation
    from thebridge.builtin.azurlane_cn.rewards_locator import check_rewards_locator
    from thebridge.builtin.azurlane_cn.story_locator import check_story_navigation
    from thebridge.builtin.azurlane_cn.story_nodes import (
        check_story_nodes,
        check_story_progress_reader,
    )
    from thebridge.builtin.text_locator.plugin import check_text_locator

    await check_text_locator()
    await check_academy_locator()
    check_battlefield()
    check_exercise()
    await check_campaign()
    await check_commission_locator()
    await check_exercise_locator()
    await check_map_observation()
    await check_event()
    check_story_nodes()
    await check_story_progress_reader()
    await check_story_navigation()
    await check_opsi_navigation()
    await check_rewards_locator()
    print("TheBridge check passed")
