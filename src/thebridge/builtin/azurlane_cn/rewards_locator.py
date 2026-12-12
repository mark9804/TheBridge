from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

from thebridge_core.contracts import Frame, Match, Rect

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextBox, TextOcrService

from .common import split_parameters, unique_match


def weekly_progress_claim(texts: Sequence[tuple[TextBox, str]]) -> TextBox | None:
    if any(re.search(r"(?i)获得道.?|^SHIPTYPE$", text) for _, text in texts):
        return None
    headers = [box for box, text in texts if "每周活跃奖励" in text]
    if len(headers) != 1:
        return None
    header = headers[0].box
    header_height = max(header.bottom - header.top, 1)
    ratios: list[tuple[TextBox, int, int]] = []
    for box, text in texts:
        match = re.fullmatch(r"(\d+)/(\d+)", text)
        if match is None:
            continue
        if 0 <= box.box.center.y - header.center.y <= 3.5 * header_height:
            ratios.append((box, int(match[1]), int(match[2])))
    if len(ratios) != 1:
        return None
    ratio_box, current, target = ratios[0]
    if target <= 0 or current < target:
        return None
    claims = [
        box
        for box, text in texts
        if text == "领取"
        and abs(box.box.center.y - ratio_box.box.center.y)
        <= 1.5 * max(box.box.bottom - box.box.top, ratio_box.box.bottom - ratio_box.box.top)
    ]
    return claims[0] if len(claims) == 1 else None


class RewardsLocator(TextLocator):
    def __init__(self, ocr: TextOcrService, rules: dict[str, TextRule]) -> None:
        super().__init__(ocr, rules)

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if locator_id == "missions.weekly-progress-claim":
            box = weekly_progress_claim(await self.read_texts(frame))
            return unique_match(frame, (box,) if box is not None else ())
        return await super().locate(frame, locator_id)


def create_rewards_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
) -> RewardsLocator:
    rules, options = split_parameters(parameters)
    if options:
        raise ValueError(f"unexpected rewards locator parameters: {sorted(options)}")
    return RewardsLocator(ocr, rules)


async def check_rewards_locator() -> None:
    from pathlib import Path

    import numpy as np
    from thebridge_core.dsl import load_task

    class FakeOcr:
        def __init__(self, ratio: str, modal: bool = False) -> None:
            self.ratio = ratio
            self.modal = modal

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            boxes = [
                TextBox("任务 MISSIONS", Rect(300, 30, 590, 105), 1.0),
                TextBox("7 每周活跃奖励", Rect(720, 270, 1040, 325), 1.0),
                TextBox("PHASE:2/20", Rect(720, 385, 960, 425), 1.0),
                TextBox(self.ratio, Rect(1460, 377, 1610, 417), 1.0),
                TextBox("领取", Rect(2820, 305, 3030, 393), 1.0),
                TextBox("0/1", Rect(1550, 760, 1630, 800), 1.0),
                TextBox("前往", Rect(2820, 690, 3030, 780), 1.0),
            ]
            if self.modal:
                boxes.append(TextBox("获得道具", Rect(1400, 680, 1800, 780), 1.0))
            return tuple(boxes)

    task = load_task(Path(__file__).with_name("tasks") / "daily-rewards.yaml")
    frame = Frame(1, np.zeros((2136, 3200, 3), dtype=np.uint8))

    ready = create_rewards_locator(task.parameters, FakeOcr("640/100"))
    match = await ready.locate(frame, "missions.weekly-progress-claim")
    assert match is not None and match.box == Rect(2820, 305, 3030, 393)

    unready = create_rewards_locator(task.parameters, FakeOcr("640/650"))
    assert await unready.locate(frame, "missions.weekly-progress-claim") is None

    blocked = create_rewards_locator(task.parameters, FakeOcr("640/100", modal=True))
    assert await blocked.locate(frame, "missions.weekly-progress-claim") is None
    print("Rewards locator check passed")
