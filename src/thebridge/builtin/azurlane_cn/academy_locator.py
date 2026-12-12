from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence

import numpy as np
from PIL import Image
from thebridge_core.contracts import Frame, Match, Rect
from thebridge_core.events import EventBus

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextBox, TextOcrService

from .common import split_parameters


def parse_resource_caps(
    texts: Sequence[tuple[TextBox, str]],
) -> tuple[tuple[int, int], tuple[int, int]] | None:
    caps: list[tuple[TextBox, int]] = []
    for box, text in texts:
        match = re.search(r"(?i)MAX[:：]?(\d+)", text)
        if match is not None:
            caps.append((box, int(match[1])))
    if len(caps) != 2:
        return None
    caps.sort(key=lambda item: item[0].box.left)
    pairs: list[tuple[int, int]] = []
    for cap_box, cap_value in caps:
        ch = max(cap_box.box.bottom - cap_box.box.top, 1)
        values = [
            (box, int(match[1]))
            for box, text in texts
            if box is not cap_box
            and not re.search(r"(?i)MAX", text)
            and (match := re.match(r"^(\d+)", text)) is not None
            and abs(box.box.center.x - cap_box.box.center.x) <= 4 * ch
            and 0 < box.box.center.y - cap_box.box.center.y <= 3.5 * ch
        ]
        if len(values) != 1:
            return None
        pairs.append((values[0][1], cap_value))
    return pairs[0], pairs[1]


class AcademyLocator(TextLocator):
    def __init__(
        self,
        ocr: TextOcrService,
        rules: dict[str, TextRule],
        events: EventBus,
    ) -> None:
        super().__init__(ocr, rules)
        self.events = events
        # Skip oil/coin if started inside the quick-panel without Home top-bar reading.
        self.collect_oil = False
        self.collect_coin = False

    async def _read_caps(self, frame: Frame) -> tuple[tuple[int, int], tuple[int, int]] | None:
        if frame.height >= 200 and frame.width >= 400:
            crop = frame.image[
                0 : max(1, int(frame.height * 0.09)),
                int(frame.width * 0.35) : int(frame.width * 0.70),
            ]
            upscaled = np.asarray(
                Image.fromarray(crop).resize(
                    (crop.shape[1] * 2, crop.shape[0] * 2),
                    Image.Resampling.BICUBIC,
                )
            )
            # Use a negative frame id so single-frame OCR caches never return full-frame boxes.
            boxes = await self.ocr.read(Frame(-frame.id, upscaled))
            parsed = parse_resource_caps(
                tuple((box, re.sub(r"\s+", "", box.text)) for box in boxes)
            )
            if parsed is not None:
                return parsed
        return parse_resource_caps(await self.read_texts(frame))

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if locator_id == "academy.home-open":
            match = await super().locate(frame, locator_id)
            if match is None:
                return None
            caps = await self._read_caps(frame)
            if caps is None:
                return None
            (oil, oil_max), (coin, coin_max) = caps
            self.collect_oil = oil < oil_max
            self.collect_coin = coin < coin_max
            self.events.emit(
                "bridge.academy.resources",
                "builtin.azurlane-cn",
                {
                    "oil": oil,
                    "oil_max": oil_max,
                    "coin": coin,
                    "coin_max": coin_max,
                    "collect_oil": self.collect_oil,
                    "collect_coin": self.collect_coin,
                    "frame_id": frame.id,
                },
            )
            return match
        if locator_id == "academy.canteen-collect":
            return await super().locate(frame, locator_id) if self.collect_oil else None
        if locator_id == "academy.canteen-skip":
            return await super().locate(frame, "academy.panel") if not self.collect_oil else None
        if locator_id == "academy.merchant-collect":
            return await super().locate(frame, locator_id) if self.collect_coin else None
        if locator_id == "academy.merchant-skip":
            return await super().locate(frame, "academy.panel") if not self.collect_coin else None
        return await super().locate(frame, locator_id)


def create_academy_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
    events: EventBus,
) -> AcademyLocator:
    rules, options = split_parameters(parameters)
    if options:
        raise ValueError(f"unexpected academy locator parameters: {sorted(options)}")
    return AcademyLocator(ocr, rules, events)


async def check_academy_locator() -> None:
    from pathlib import Path

    from thebridge_core.dsl import load_task

    class FakeOcr:
        def __init__(self, oil: str, coin: str) -> None:
            self.oil = oil
            self.coin = coin
            self.in_panel = False

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            if self.in_panel:
                return (
                    TextBox("海军食堂", Rect(250, 590, 450, 646), 1.0),
                    TextBox("小卖部", Rect(720, 590, 910, 646), 1.0),
                    TextBox("大讲堂", Rect(1160, 590, 1350, 646), 1.0),
                )
            return (
                TextBox("出击", Rect(2800, 1650, 2980, 1740), 1.0),
                TextBox("建造", Rect(2600, 2000, 2720, 2060), 1.0),
                TextBox("1手册", Rect(46, 288, 233, 350), 1.0),
                TextBox("MAX:14000", Rect(1330, 15, 1510, 55), 1.0),
                TextBox(self.oil, Rect(1370, 65, 1510, 120), 1.0),
                TextBox("MAX:92400", Rect(1765, 15, 1955, 55), 1.0),
                TextBox(self.coin, Rect(1790, 65, 2010, 120), 1.0),
            )

    task = load_task(Path(__file__).with_name("tasks") / "daily-academy.yaml")
    frame = Frame(1, np.zeros((2136, 3200, 3), dtype=np.uint8))

    # Over-cap on both oil and coin -> skips both canteen and merchant.
    over_ocr = FakeOcr("20303", "193524+")
    over = create_academy_locator(task.parameters, over_ocr, EventBus())
    assert await over.locate(frame, "academy.home-open") is not None
    assert not over.collect_oil and not over.collect_coin
    over_ocr.in_panel = True
    panel = Frame(2, np.zeros((2136, 3200, 3), dtype=np.uint8))
    assert await over.locate(panel, "academy.canteen-collect") is None
    assert await over.locate(panel, "academy.canteen-skip") is not None
    assert await over.locate(panel, "academy.merchant-collect") is None
    assert await over.locate(panel, "academy.merchant-skip") is not None

    # Under-cap oil, over-cap coin -> collects canteen only, skips merchant.
    mixed_ocr = FakeOcr("8000", "92400")
    mixed = create_academy_locator(task.parameters, mixed_ocr, EventBus())
    assert await mixed.locate(frame, "academy.home-open") is not None
    assert mixed.collect_oil and not mixed.collect_coin
    mixed_ocr.in_panel = True
    assert await mixed.locate(panel, "academy.canteen-collect") is not None
    assert await mixed.locate(panel, "academy.canteen-skip") is None
    assert await mixed.locate(panel, "academy.merchant-collect") is None
    assert await mixed.locate(panel, "academy.merchant-skip") is not None
    print("Academy locator check passed")


if __name__ == "__main__":
    asyncio.run(check_academy_locator())
