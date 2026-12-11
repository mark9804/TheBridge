from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from thebridge_core.contracts import Frame, Match

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextOcrService

from .common import split_parameters, unique_match


class Stages(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    hard: str = Field(pattern=r"^[1-9]\d*-[1-9]\d*$")
    normal: str = Field(pattern=r"^[1-9]\d*-[1-9]\d*$")


class CampaignConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stages: Stages
    mode: Literal["hard", "normal"]
    runs: int = Field(ge=1, le=3)


class CampaignLocator(TextLocator):
    def __init__(
        self,
        ocr: TextOcrService,
        rules: dict[str, TextRule],
        *,
        stage: str,
        mode: Literal["hard", "normal"],
        runs: int,
    ) -> None:
        super().__init__(ocr, rules)
        self.chapter = int(stage.split("-", 1)[0])
        self.stage_pattern = re.compile(rf"^{re.escape(stage)}(?!\d)")
        self.mode = mode
        self.runs = runs

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if locator_id not in {
            "campaign.next-chapter",
            "campaign.previous-chapter",
            "campaign.mode-switch",
            "campaign.stage",
            "campaign.briefing-go",
            "campaign.runs-increase",
            "campaign.runs-decrease",
            "campaign.runs-start",
            "campaign.result-leave",
        }:
            return await super().locate(frame, locator_id)

        texts = await self.read_texts(frame)
        if locator_id == "campaign.briefing-go":
            if not any(self.stage_pattern.search(text) for _, text in texts):
                return None
            return unique_match(frame, [box for box, text in texts if text == "立刻前往"])

        if locator_id == "campaign.result-leave":
            if not any("合计获得奖励" in text for _, text in texts) or not any(
                "连续作战已完成" in text for _, text in texts
            ):
                return None
            results = [
                match
                for _, text in texts
                if (match := re.fullmatch(r"计划连续作战(\d+)次，实际完成作战(\d+)次[。.]?", text))
            ]
            if len(results) != 1:
                return None
            planned, actual = map(int, results[0].groups())
            if planned != self.runs or not (1 <= actual <= planned):
                return None
            return unique_match(frame, [box for box, text in texts if text == "离开"])

        if locator_id.startswith("campaign.runs-"):
            labels = [box for box, text in texts if text == "作战次数"]
            if len(labels) != 1 or not any(text == "连续作战" for _, text in texts):
                return None
            anchor = labels[0].box
            counts = [
                (box, int(text))
                for box, text in texts
                if re.fullmatch(r"\d+", text)
                and box.box.left > anchor.right
                and abs(box.box.center.y - anchor.center.y)
                <= 1.5 * max(box.box.bottom - box.box.top, anchor.bottom - anchor.top)
            ]
            if len(counts) != 1:
                return None
            current_runs = counts[0][1]
            if locator_id == "campaign.runs-increase":
                if current_runs >= self.runs:
                    return None
                return await super().locate(frame, "campaign.runs-plus")
            if locator_id == "campaign.runs-decrease":
                if current_runs <= self.runs:
                    return None
                return await super().locate(frame, "campaign.runs-minus")
            if current_runs != self.runs:
                return None
            return unique_match(frame, [box for box, text in texts if text == "出击"])

        chapters = {
            int(match.group(1)) for _, text in texts if (match := re.fullmatch(r"第(\d+)章", text))
        }
        if len(chapters) != 1:
            return None
        current_chapter = next(iter(chapters))

        if locator_id == "campaign.next-chapter":
            if current_chapter >= self.chapter:
                return None
            candidates = [box for box, text in texts if text == "下一章"]
        elif locator_id == "campaign.previous-chapter":
            if current_chapter <= self.chapter:
                return None
            candidates = [box for box, text in texts if text == "上一章"]
        else:
            # The map button names the mode it switches to, not the active mode.
            switches = {text for _, text in texts if text in {"困难", "普通"}}
            if len(switches) != 1:
                return None
            switch_label = next(iter(switches))
            desired_switch = "困难" if self.mode == "hard" else "普通"
            if locator_id == "campaign.mode-switch":
                if switch_label != desired_switch:
                    return None
                # Step down in normal mode before entering hard mode; higher normal
                # chapters may not have hard mode unlocked.
                if self.mode == "hard" and current_chapter > self.chapter:
                    return None
                candidates = [box for box, text in texts if text == desired_switch]
            else:
                if current_chapter != self.chapter or switch_label == desired_switch:
                    return None
                candidates = [box for box, text in texts if self.stage_pattern.search(text)]
        return unique_match(frame, candidates)


def create_campaign_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
) -> CampaignLocator:
    rules, options = split_parameters(parameters)
    config = CampaignConfig.model_validate(options)
    stage = config.stages.hard if config.mode == "hard" else config.stages.normal
    return CampaignLocator(
        ocr,
        rules,
        stage=stage,
        mode=config.mode,
        runs=config.runs,
    )


async def check_campaign() -> None:
    from pathlib import Path

    import numpy as np
    from thebridge_core.contracts import Rect
    from thebridge_core.dsl import load_task

    from thebridge.vision import TextBox

    class FakeOcr:
        def __init__(self) -> None:
            self.boxes: tuple[TextBox, ...] = ()

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            return self.boxes

    task = load_task(Path(__file__).with_name("tasks") / "daily-campaign.yaml")
    ocr = FakeOcr()
    locator = create_campaign_locator(task.parameters, ocr)
    pixels = np.zeros((300, 600, 3), dtype=np.uint8)
    frame_id = 0

    def next_frame(*boxes: TextBox) -> Frame:
        nonlocal frame_id
        frame_id += 1
        ocr.boxes = boxes
        return Frame(frame_id, pixels)

    # Chapter stepping.
    f = next_frame(
        TextBox("第11章", Rect(20, 20, 100, 40), 1.0),
        TextBox("下一章", Rect(500, 120, 560, 140), 1.0),
        TextBox("上一章", Rect(20, 120, 80, 140), 1.0),
    )
    assert await locator.locate(f, "campaign.next-chapter") is not None
    assert await locator.locate(f, "campaign.previous-chapter") is None

    f = next_frame(
        TextBox("第13章", Rect(20, 20, 100, 40), 1.0),
        TextBox("下一章", Rect(500, 120, 560, 140), 1.0),
        TextBox("上一章", Rect(20, 120, 80, 140), 1.0),
    )
    assert await locator.locate(f, "campaign.previous-chapter") is not None
    assert await locator.locate(f, "campaign.next-chapter") is None

    # Higher normal chapters may not have hard mode unlocked; step down first.
    f = next_frame(
        TextBox("第14章", Rect(20, 20, 100, 40), 1.0),
        TextBox("困难", Rect(20, 240, 80, 260), 1.0),
        TextBox("上一章", Rect(20, 120, 80, 140), 1.0),
    )
    assert await locator.locate(f, "campaign.mode-switch") is None
    assert await locator.locate(f, "campaign.previous-chapter") is not None

    # Mode switch inversion: button shows "困难" while currently in normal mode.
    f = next_frame(
        TextBox("第12章", Rect(20, 20, 100, 40), 1.0),
        TextBox("困难", Rect(20, 240, 80, 260), 1.0),
        TextBox("12-2 关卡", Rect(200, 120, 290, 140), 1.0),
    )
    assert await locator.locate(f, "campaign.mode-switch") is not None
    assert await locator.locate(f, "campaign.stage") is None

    f = next_frame(
        TextBox("第12章", Rect(20, 20, 100, 40), 1.0),
        TextBox("普通", Rect(20, 240, 80, 260), 1.0),
        TextBox("12-2 关卡", Rect(200, 120, 290, 140), 1.0),
    )
    assert await locator.locate(f, "campaign.mode-switch") is None
    assert await locator.locate(f, "campaign.stage") is not None

    # Briefing confirmation requires matching target stage.
    f = next_frame(
        TextBox("12-2 关卡", Rect(100, 40, 200, 60), 1.0),
        TextBox("立刻前往", Rect(400, 220, 480, 240), 1.0),
    )
    assert await locator.locate(f, "campaign.briefing-go") is not None
    f = next_frame(
        TextBox("12-4 关卡", Rect(100, 40, 200, 60), 1.0),
        TextBox("立刻前往", Rect(400, 220, 480, 240), 1.0),
    )
    assert await locator.locate(f, "campaign.briefing-go") is None

    # Runs adjustment via offset rules and start confirmation.
    for count, expected_id in ((2, "campaign.runs-increase"), (4, "campaign.runs-decrease")):
        f = next_frame(
            TextBox("连续作战", Rect(200, 20, 280, 40), 1.0),
            TextBox("作战次数", Rect(100, 120, 180, 140), 1.0),
            TextBox(str(count), Rect(240, 120, 260, 140), 1.0),
            TextBox("出击", Rect(400, 220, 460, 240), 1.0),
        )
        matched = await locator.locate(f, expected_id)
        assert matched is not None
        assert await locator.locate(f, "campaign.runs-start") is None

    f = next_frame(
        TextBox("连续作战", Rect(200, 20, 280, 40), 1.0),
        TextBox("作战次数", Rect(100, 120, 180, 140), 1.0),
        TextBox("3", Rect(240, 120, 260, 140), 1.0),
        TextBox("出击", Rect(400, 220, 460, 240), 1.0),
    )
    assert await locator.locate(f, "campaign.runs-increase") is None
    assert await locator.locate(f, "campaign.runs-decrease") is None
    assert await locator.locate(f, "campaign.runs-start") is not None

    # Result leave accepts full completion and partial completion (1 <= actual <= planned).
    for summary, should_leave in (
        ("计划连续作战3次，实际完成作战3次。", True),
        ("计划连续作战3次，实际完成作战2次。", True),
        ("计划连续作战3次，实际完成作战1次", True),
        ("计划连续作战3次，实际完成作战0次。", False),
        ("计划连续作战3次，实际完成作战4次。", False),
        ("计划连续作战2次，实际完成作战2次。", False),
    ):
        f = next_frame(
            TextBox("合计获得奖励", Rect(100, 20, 220, 40), 1.0),
            TextBox("连续作战已完成", Rect(100, 50, 240, 70), 1.0),
            TextBox(summary, Rect(100, 80, 400, 100), 1.0),
            TextBox("离开", Rect(420, 220, 480, 240), 1.0),
        )
        assert (await locator.locate(f, "campaign.result-leave") is not None) == should_leave

    print("Campaign locator check passed")


if __name__ == "__main__":
    asyncio.run(check_campaign())
