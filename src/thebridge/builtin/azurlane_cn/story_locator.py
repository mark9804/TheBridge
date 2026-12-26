from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, model_validator
from thebridge_core.contracts import Frame, Match, Rect
from thebridge_core.events import EventBus

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextOcrService

from .common import split_parameters
from .story_nodes import STORY_CODE, StoryNode, find_story_nodes, read_story_progress


class StoryConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    swipe_region: tuple[float, float, float, float]
    max_swipes_without_progress: int = Field(ge=2)

    @model_validator(mode="after")
    def valid_region(self) -> StoryConfig:
        left, top, right, bottom = self.swipe_region
        if not (0 <= left < right <= 1 and 0 <= top < bottom <= 1):
            raise ValueError("swipe_region must be a normalized rectangle")
        return self


@dataclass(frozen=True, slots=True)
class _ListSnapshot:
    layout: tuple[float, ...]
    labels: tuple[str, ...]
    progress: tuple[int, int]


class StoryLocator(TextLocator):
    def __init__(
        self,
        ocr: TextOcrService,
        rules: dict[str, TextRule],
        config: StoryConfig,
        events: EventBus,
    ) -> None:
        super().__init__(ocr, rules)
        self.config, self.events = config, events
        self.direction = "left"
        self.swipes = 0
        self.boundaries = 0
        self.pending_count: int | None = None
        self.entered = False
        self.progress: tuple[int, int] | None = None
        self._previous: _ListSnapshot | None = None
        self._before_swipe: _ListSnapshot | None = None
        self._list_frame: Frame | None = None
        self._list_match: Match | None = None
        self.candidates: tuple[StoryNode, ...] = ()

    @staticmethod
    def _same_layout(first: tuple[float, ...], second: tuple[float, ...]) -> bool:
        return (
            bool(first)
            and len(first) == len(second)
            and all(abs(a - b) < 0.01 for a, b in zip(first, second, strict=True))
        )

    def _emit(self, kind: str, **data: object) -> None:
        self.events.emit(f"bridge.story.{kind}", "builtin.azurlane-cn", data)

    async def _counter(self, frame: Frame) -> tuple[Match | None, tuple[int, int] | None]:
        if self._list_frame is frame and self._list_match is not None and self.progress is not None:
            return self._list_match, self.progress
        match = await super().locate(frame, "story.returned")
        if match is None:
            return None, None
        progress = await read_story_progress(frame, await self.read_texts(frame), self.ocr)
        return match, progress

    async def _list(self, frame: Frame) -> Match | None:
        if self._list_frame is frame:
            return self._list_match
        self._list_frame, self._list_match = frame, None
        match, progress = await self._counter(frame)
        if match is None or progress is None:
            self._previous = None
            return None
        texts = await self.read_texts(frame)
        labels = tuple(
            sorted(
                code.upper()
                for box, text in texts
                if 0.18 < box.box.center.y / frame.height < 0.85
                for code in STORY_CODE.findall(text)
            )
        )
        layout = tuple(
            sorted(
                box.box.center.x / frame.width
                for box, text in texts
                if re.fullmatch(r"STORY", text, re.I)
                and 0.18 < box.box.center.y / frame.height < 0.85
            )
        )
        previous = self._previous
        self._previous = _ListSnapshot(layout, labels, progress)
        if (
            previous is None
            or progress != previous.progress
            or not self._same_layout(layout, previous.layout)
        ):
            return None
        if self.pending_count is not None:
            if progress[0] > self.pending_count:
                self.pending_count = None
                self.entered = False
                self.swipes = self.boundaries = 0
                self.direction = "left"
            elif self.entered:
                raise RuntimeError("Story returned without increasing the completion counter")
            else:
                return None
        if progress != self.progress:
            self._emit("progress", frame_id=frame.id, completed=progress[0], total=progress[1])
            self.progress = progress
        if self._before_swipe is not None:
            # Equally spaced new nodes can occupy the old nodes' screen positions.
            if (
                labels
                and labels == self._before_swipe.labels
                and self._same_layout(layout, self._before_swipe.layout)
            ):
                self.direction = "right" if self.direction == "left" else "left"
                self.boundaries += 1
                self._emit("boundary", frame_id=frame.id, next_direction=self.direction)
            self._before_swipe = None
        self.candidates = tuple(
            node
            for node in find_story_nodes(frame, texts, progress=progress)
            if not node.completed and not node.locked
        )
        self._list_match = match
        return match

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if not locator_id.startswith("story-nav."):
            match = await super().locate(frame, locator_id)
            if locator_id == "story.playing" and match is not None:
                self.entered = True
                self._previous = None
            return match
        if locator_id == "story-nav.opened":
            playing = await self.locate(frame, "story.playing")
            if playing is not None:
                return playing
            match, progress = await self._counter(frame)
            if progress and self.pending_count is not None and progress[0] > self.pending_count:
                return match
            return None
        if locator_id == "story-nav.completed":
            match, progress = await self._counter(frame)
            return match if progress and progress[0] == progress[1] else None
        match = await self._list(frame)
        if match is None:
            return None
        if locator_id == "story-nav.list":
            return match
        if locator_id == "story-nav.next":
            if not self.candidates or self.progress is None:
                return None
            node = min(self.candidates, key=lambda item: (item.box.left, item.box.top))
            self.pending_count, _ = self.progress
            self.entered = False
            self._emit(
                "selected",
                frame_id=frame.id,
                label=node.label,
                completed=self.pending_count,
                gold_fraction=node.gold_fraction,
            )
            return Match(frame.id, node.box)
        if locator_id in ("story-nav.swipe-left", "story-nav.swipe-right"):
            if self.candidates or locator_id != f"story-nav.swipe-{self.direction}":
                return None
            if self.boundaries >= 2 or self.swipes >= self.config.max_swipes_without_progress:
                raise RuntimeError("No unlocked incomplete story found after scanning the list")
            self.swipes += 1
            self._before_swipe = self._previous
            self._previous = None
            left, top, right, bottom = self.config.swipe_region
            region = Rect(
                round(left * frame.width),
                round(top * frame.height),
                round(right * frame.width),
                round(bottom * frame.height),
            )
            self._emit("scroll", frame_id=frame.id, direction=self.direction, count=self.swipes)
            return Match(frame.id, region)
        raise KeyError(locator_id)


def create_story_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
    events: EventBus,
) -> StoryLocator:
    rules, options = split_parameters(parameters)
    config = StoryConfig.model_validate(options)
    return StoryLocator(ocr, rules, config, events)


async def check_story_navigation() -> None:
    from pathlib import Path
    from unittest.mock import patch

    import numpy as np
    from thebridge_core.dsl import load_task
    from thebridge_core.runner import StateRunner

    from thebridge.builtin.text_locator.plugin import parse_text_rules
    from thebridge.vision import TextBox

    task = load_task(Path(__file__).with_name("tasks") / "event-story-all.yaml")

    class Ocr:
        def __init__(self) -> None:
            self.texts: tuple[TextBox, ...] = ()

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            return self.texts

    ocr = Ocr()
    locator = create_story_locator(task.parameters, ocr, EventBus())
    frame_id = 0

    def frame(completed: int = 6, playing: bool = False, node_id: str = "EP2-3") -> Frame:
        nonlocal frame_id
        frame_id += 1
        values = (
            ("跳过", "自动")
            if playing
            else ("活动・剧情", f"已完成阶段：{completed}/26", "STORY", f"完成{node_id}")
        )
        ocr.texts = tuple(TextBox(value, Rect(50, 40, 100, 50), 1.0) for value in values)
        return Frame(frame_id, np.zeros((100, 200, 3), dtype=np.uint8))

    node = StoryNode("未完成剧情", Rect(50, 50, 100, 60), Rect(20, 40, 40, 60), False, False, 0.0)
    with patch(__name__ + ".find_story_nodes", return_value=(node,)):
        assert await locator.locate(frame(), "story-nav.list") is None
        current = frame()
        assert await locator.locate(current, "story-nav.list") is not None
        assert await locator.locate(current, "story-nav.next") is not None
        assert locator.pending_count == 6
        assert await locator.locate(frame(playing=True), "story.playing") is not None
        assert await locator.locate(frame(7), "story-nav.list") is None
        current = frame(7)
        assert await locator.locate(current, "story-nav.list") is not None
        assert locator.pending_count is None and locator.progress == (7, 26)
        assert await locator.locate(current, "story-nav.next") is not None
        await locator.locate(frame(playing=True), "story.playing")
        await locator.locate(frame(7), "story-nav.list")
        try:
            await locator.locate(frame(7), "story-nav.list")
        except RuntimeError as exc:
            assert "without increasing" in str(exc)
        else:
            raise AssertionError("Unchanged story progress must stop repeated entry")

    locator = create_story_locator(task.parameters, ocr, EventBus())
    with patch(__name__ + ".find_story_nodes", return_value=()):
        await locator.locate(frame(node_id="EX-1"), "story-nav.list")
        current = frame(node_id="EX-1")
        await locator.locate(current, "story-nav.list")
        assert await locator.locate(current, "story-nav.swipe-left") is not None
        await locator.locate(frame(node_id="EX-1"), "story-nav.list")
        current = frame(node_id="EX-1")
        await locator.locate(current, "story-nav.list")
        assert locator.direction == "right"
        assert await locator.locate(current, "story-nav.swipe-right") is not None
        await locator.locate(frame(node_id="EP3-1"), "story-nav.list")
        await locator.locate(frame(node_id="EP3-1"), "story-nav.list")
        assert locator.direction == "right" and locator.boundaries == 1
        assert await locator.locate(frame(26), "story-nav.completed") is not None
        assert await locator.locate(frame(25), "story-nav.completed") is None

    # Unmocked integration: cropped progress succeeds even when full-frame progress is garbled.
    pixels = np.zeros((600, 1000, 3), dtype=np.uint8)
    pixels[280:320, 65:100] = (50, 210, 245)  # completed gold icon
    pixels[280:320, 365:400] = (245, 245, 245)  # incomplete white icon
    pixels[280:320, 665:700] = (245, 245, 245)  # locked white icon

    class IntegratedOcr:
        async def read(self, target: Frame) -> tuple[TextBox, ...]:
            if target.width < 1000:
                return (TextBox("7/26", Rect(1, 1, 40, 20), 1.0),)
            return (
                TextBox("活动・剧情", Rect(20, 10, 120, 30), 1.0),
                TextBox("已完成阶段：27/26", Rect(800, 560, 950, 580), 1.0),
                TextBox("STORY", Rect(120, 260, 180, 275), 1.0),
                TextBox("EP1-1已读剧情", Rect(125, 290, 270, 310), 1.0),
                TextBox("STORY", Rect(420, 260, 480, 275), 1.0),
                TextBox("EP1-2未读剧情", Rect(425, 290, 570, 310), 1.0),
                TextBox("STORY", Rect(720, 260, 780, 275), 1.0),
                TextBox("完成EP1-2", Rect(725, 290, 870, 310), 1.0),
            )

    integrated = create_story_locator(task.parameters, IntegratedOcr(), EventBus())
    assert await integrated.locate(Frame(1, pixels), "story-nav.list") is None
    stable_frame = Frame(2, pixels)
    assert await integrated.locate(stable_frame, "story-nav.list") is not None
    chosen = await integrated.locate(stable_frame, "story-nav.next")
    assert chosen is not None and chosen.box == Rect(425, 290, 570, 310)
    assert integrated.progress == (7, 26)

    class RewardReplay:
        index = 0

        def __init__(self) -> None:
            self.taps: list[int] = []

        async def screenshot(self) -> Frame:
            self.index += 1
            assert self.index <= 6, "Reward exit did not settle"
            return Frame(self.index, np.zeros((100, 200, 3), dtype=np.uint8))

        async def read(self, target: Frame) -> tuple[TextBox, ...]:
            values = (
                ("获得道具", "心智魔方", "点击继续")
                if abs(target.id) <= 2
                else ("活动・剧情", "已完成阶段：26/26已领取", "STORY")
            )
            return tuple(TextBox(value, Rect(50, 40, 100, 50), 1.0) for value in values)

        async def tap(self, point: object) -> None:
            self.taps.append(self.index)

    for filename, terminal in (
        ("event-story-all.yaml", "completed"),
        ("event-story.yaml", "returned"),
    ):
        replay = RewardReplay()
        reward_task = load_task(Path(__file__).with_name("tasks") / filename)
        reward_locator = (
            create_story_locator(reward_task.parameters, replay, EventBus())
            if terminal == "completed"
            else TextLocator(replay, parse_text_rules(reward_task.parameters["locators"]))
        )
        result = await StateRunner(EventBus()).run(reward_task, replay, reward_locator)
        assert result.final_state == terminal and replay.taps == [1]

    # Non-cube story rewards are accepted, while research reward popups stay excluded.
    ocr.texts = tuple(
        TextBox(value, Rect(10, 10, 30, 20), 1.0) for value in ("获得道具", "石油", "点击继续")
    )
    assert (
        await create_story_locator(task.parameters, ocr, EventBus()).locate(
            Frame(1, np.zeros((100, 200, 3), dtype=np.uint8)), "story.reward-continue"
        )
        is not None
    )
    ocr.texts = tuple(
        TextBox(value, Rect(10, 10, 30, 20), 1.0)
        for value in ("获得道具", "特装原型", "蓝图", "点击继续")
    )
    assert (
        await create_story_locator(task.parameters, ocr, EventBus()).locate(
            Frame(1, np.zeros((100, 200, 3), dtype=np.uint8)), "story.reward-continue"
        )
        is None
    )
    print("Story navigation checks passed")


if __name__ == "__main__":
    asyncio.run(check_story_navigation())
