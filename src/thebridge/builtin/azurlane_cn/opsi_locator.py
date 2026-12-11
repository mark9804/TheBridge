from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field
from thebridge_core.contracts import Frame, Match, Rect
from thebridge_core.events import EventBus

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextBox, TextOcrService

from .common import split_parameters


class OpsiConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exclude_patterns: tuple[re.Pattern[str], ...] = ()
    empty_board_pattern: re.Pattern[str] | None = None
    submission_rules: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class MissionRow:
    title: str
    action: str
    button: Rect
    confidence: float


def mission_title(text: str) -> str | None:
    if "仲裁机关" in text:
        return text.replace("：", ":")
    match = re.fullmatch(r"([\u4e00-\u9fff]+)[^\w|]+([IVX1l|]+|三)", text)
    if match is None:
        return None
    tier = match[2].translate(str.maketrans({"1": "I", "l": "I", "|": "I", "三": "III"}))
    return f"{match[1]}·{tier}"


def mission_rows(
    texts: Sequence[tuple[TextBox, str]],
    actions: tuple[str, ...],
) -> tuple[MissionRow, ...] | None:
    buttons = sorted(
        ((box, text) for box, text in texts if text in actions), key=lambda item: item[0].box.top
    )
    rows = []
    for button, action in buttons:
        titles = [
            title
            for box, text in texts
            if (title := mission_title(text)) is not None
            and box.box.right < button.box.left
            and 0
            <= button.box.center.y - box.box.center.y
            <= 2.5 * max(box.box.bottom - box.box.top, button.box.bottom - button.box.top)
        ]
        if len(titles) != 1:
            return None
        rows.append(MissionRow(titles[0], action, button.box, button.confidence))
    return tuple(rows)


class OpsiLocator(TextLocator):
    def __init__(
        self,
        ocr: TextOcrService,
        rules: dict[str, TextRule],
        config: OpsiConfig,
        events: EventBus,
    ) -> None:
        super().__init__(ocr, rules)
        self.config, self.events = config, events
        # Tracks (title, count_before_completion) for the currently selected mission.
        self.pending: tuple[str, int] | None = None
        self.reward_seen = False
        self.accepted: str | None = None
        self.only_excluded = False
        self.completed = 0

    def _excluded(self, title: str) -> bool:
        return any(pattern.search(title) for pattern in self.config.exclude_patterns)

    def _emit(self, kind: str, **data: object) -> None:
        self.events.emit(f"bridge.opsi.{kind}", "builtin.azurlane-cn", data)

    async def _summary(self, frame: Frame) -> tuple[Match | None, tuple[MissionRow, ...]]:
        match = await super().locate(frame, "opsi.summary-page")
        if match is None:
            return None, ()
        rows = mission_rows(await self.read_texts(frame), ("查看", "领取"))
        if rows is None:
            return None, ()
        titles = tuple(row.title for row in rows)
        if self.accepted is not None:
            accepted_title = self.accepted
            if accepted_title not in titles:
                names = [
                    title
                    for title in titles
                    if title.partition("·")[0] == accepted_title.partition("·")[0]
                ]
                # Refill adds one mission to a list previously containing only exclusions.
                if not self.only_excluded or len(names) != 1:
                    return None, ()
                accepted_title = names[0]
            self._emit("accepted", title=accepted_title, frame_id=frame.id)
            self.accepted = None
            self.only_excluded = False
        if self.pending is not None:
            title, previous_count = self.pending
            if not self.reward_seen:
                return None, ()
            current_count = sum(1 for item in titles if item == title)
            if current_count >= previous_count:
                # Wait for the next frame while the completed row fades out.
                return None, ()
            self.pending = None
            self.reward_seen = False
            self.completed += 1
            self._emit("completed", title=title, total=self.completed, frame_id=frame.id)
        return match, rows

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if locator_id in {"opsi.reward-leave", "opsi.item-continue"}:
            if self.pending is None:
                return None
            match = await super().locate(frame, locator_id)
            if match is not None:
                self.reward_seen = True
            return match
        if locator_id == "opsi.exchange-confirm":
            rule_id = self.config.submission_rules.get(self.pending[0]) if self.pending else None
            if rule_id is None:
                return None
            return await super().locate(frame, rule_id)
        if locator_id in {"opsi.summary-ready", "opsi.next", "opsi.claim", "opsi.refill"}:
            match, rows = await self._summary(frame)
            if match is None:
                return None
            if locator_id == "opsi.summary-ready":
                return match
            candidates = [row for row in rows if not self._excluded(row.title)]
            if locator_id == "opsi.refill":
                if candidates:
                    return None
                button = await super().locate(frame, "opsi.summary-board")
                if button is not None:
                    self.only_excluded = True
                return button
            if not candidates:
                return None
            action = "领取" if locator_id == "opsi.claim" else "查看"
            candidates = [row for row in candidates if row.action == action]
            if not candidates:
                return None
            row = candidates[0]
            previous_count = sum(1 for item in rows if item.title == row.title)
            self.pending = (row.title, previous_count)
            self.reward_seen = False
            self.only_excluded = False
            self._emit("selected", title=row.title, action=row.action, frame_id=frame.id)
            return Match(frame.id, row.button, row.confidence)
        if locator_id in {
            "opsi.accept",
            "opsi.completed",
            "opsi.board-verify-held",
            "opsi.board-unverified",
        }:
            board = await super().locate(frame, "opsi.board-page")
            if board is None:
                return None
            texts = await self.read_texts(frame)
            rows = mission_rows(texts, ("接受",))
            if rows is None:
                return None
            candidates = [row for row in rows if not self._excluded(row.title)]
            if locator_id == "opsi.accept":
                if not candidates:
                    return None
                row = candidates[0]
                self.accepted = row.title
                self._emit("accepting", title=row.title, frame_id=frame.id)
                return Match(frame.id, row.button, row.confidence)
            empty = self.config.empty_board_pattern is not None and any(
                self.config.empty_board_pattern.search(text) for _, text in texts
            )
            if locator_id == "opsi.completed":
                return board if self.only_excluded and empty and not rows else None
            if locator_id == "opsi.board-verify-held":
                return board if empty and not rows and not self.only_excluded else None
            return board if not candidates and not (self.only_excluded and empty) else None
        return await super().locate(frame, locator_id)


def create_opsi_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
    events: EventBus,
) -> OpsiLocator:
    rules, options = split_parameters(parameters)
    config = OpsiConfig.model_validate(options)
    return OpsiLocator(ocr, rules, config, events)


async def check_opsi_navigation() -> None:
    from pathlib import Path

    import numpy as np
    from thebridge_core.dsl import load_task

    assert mission_title("实验测试-1") == "实验测试·I"
    assert mission_title("港口防御-1I") == "港口防御·II"
    assert mission_title("港口防御•1") == "港口防御·I"
    assert mission_title("港口防御·三") == "港口防御·III"
    assert mission_title("商船护卫・1II") == "商船护卫·III"
    assert mission_title("商船护卫・IV") == "商船护卫·IV"

    class FakeOcr:
        def __init__(self) -> None:
            self.titles: list[str] = ["商船护卫・IV", "远洋物资回收・|1", "普通作战：仲裁机关"]
            self.mode = "summary"
            self.row_actions: dict[str, str] = {}
            self.amount = "2000"
            self.item = "作战补给凭证"

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            summary = self.mode in {"summary", "confirmation", "reward"}
            header = "任务总汇" if summary else "日常任务板"
            rows = [TextBox(header, Rect(10, 5, 70, 20), 1)]
            if summary:
                rows.append(TextBox("主线历程", Rect(80, 5, 150, 20), 1))
                rows.append(TextBox("日常任务板", Rect(160, 5, 240, 20), 1))
            if self.mode == "empty":
                return tuple(rows + [TextBox("当前没有任务可以接取", Rect(10, 50, 180, 70), 1)])
            action = "查看" if summary else "接受"
            for index, title in enumerate(self.titles):
                y = 35 + index * 70
                rows.extend(
                    (
                        TextBox(title, Rect(30, y, 200, y + 20), 1),
                        TextBox(
                            self.row_actions.get(title, action),
                            Rect(250, y + 20, 280, y + 35),
                            1,
                        ),
                    )
                )
            modal: tuple[str, ...] = ()
            if self.mode == "confirmation":
                modal = ("是否提交以下物品？", self.amount, self.item, "取消", "确定")
            elif self.mode == "reward":
                modal = ("获得道县", "点击继续")
            rows.extend(TextBox(text, Rect(10, 220, 180, 240), 1) for text in modal)
            return tuple(rows)

    task = load_task(Path(__file__).with_name("tasks") / "opsi-daily.yaml")
    ocr = FakeOcr()
    locator = create_opsi_locator(task.parameters, ocr, EventBus())

    def frame(n: int) -> Frame:
        return Frame(n, np.zeros((300, 300, 3), dtype=np.uint8))

    chosen = await locator.locate(frame(1), "opsi.next")
    assert chosen is not None and locator.pending == ("商船护卫·IV", 1)
    assert await locator.locate(frame(2), "opsi.summary-ready") is None
    # Fade-out transient frame after reward still showing the completed row must not crash.
    locator.reward_seen = True
    assert await locator.locate(frame(3), "opsi.summary-ready") is None
    assert locator.completed == 0
    ocr.titles = ocr.titles[1:]
    assert await locator.locate(frame(4), "opsi.summary-ready") is not None
    assert locator.completed == 1
    assert await locator.locate(frame(5), "opsi.next") is not None
    locator.reward_seen = True
    ocr.titles = ocr.titles[1:]
    assert await locator.locate(frame(6), "opsi.summary-ready") is not None
    assert await locator.locate(frame(7), "opsi.next") is None
    assert locator.completed == 2

    # Last row completion without any trailing sentinel row (list becomes empty).
    solo_ocr = FakeOcr()
    solo_ocr.titles = ["商船护卫・IV"]
    solo = create_opsi_locator(task.parameters, solo_ocr, EventBus())
    assert await solo.locate(frame(1), "opsi.next") is not None
    solo.reward_seen = True
    assert await solo.locate(frame(2), "opsi.summary-ready") is None
    solo_ocr.titles = []
    assert await solo.locate(frame(3), "opsi.summary-ready") is not None
    assert solo.completed == 1
    assert await solo.locate(frame(4), "opsi.next") is None
    assert await solo.locate(frame(4), "opsi.refill") is not None
    solo_ocr.mode = "empty"
    assert await solo.locate(frame(5), "opsi.completed") is not None

    # Duplicate mission titles complete once count drops by one.
    dup_ocr = FakeOcr()
    dup_ocr.titles = ["商船护卫・IV", "商船护卫・IV"]
    dup = create_opsi_locator(task.parameters, dup_ocr, EventBus())
    assert await dup.locate(frame(1), "opsi.next") is not None
    assert dup.pending == ("商船护卫·IV", 2)
    dup.reward_seen = True
    assert await dup.locate(frame(2), "opsi.summary-ready") is None
    dup_ocr.titles = ["商船护卫・IV"]
    assert await dup.locate(frame(3), "opsi.summary-ready") is not None
    assert dup.completed == 1 and dup.pending is None

    missing = ((TextBox("查看", Rect(250, 20, 280, 40), 1), "查看"),)
    assert mission_rows(missing, ("查看", "领取")) is None
    ocr.mode, ocr.titles = "board", ["物资打捞・1"]
    assert await locator.locate(frame(8), "opsi.accept") is not None
    assert locator.accepted == "物资打捞·I"
    ocr.mode, ocr.titles = "summary", ["普通作战：仲裁机关"]
    assert await locator.locate(frame(9), "opsi.summary-ready") is None
    ocr.titles.insert(0, "物资打捞·I")
    assert await locator.locate(frame(10), "opsi.summary-ready") is not None
    assert locator.accepted is None
    ocr.mode = "empty"
    assert await locator.locate(frame(11), "opsi.completed") is None
    assert await locator.locate(frame(11), "opsi.board-verify-held") is not None
    locator.only_excluded = True
    assert await locator.locate(frame(12), "opsi.completed") is not None
    assert await locator.locate(frame(12), "opsi.board-verify-held") is None

    ocr.mode, ocr.titles = "summary", ["补给兑换·II", "普通作战：仲裁机关"]
    ocr.row_actions = {"补给兑换·II": "领取"}
    locator = create_opsi_locator(task.parameters, ocr, EventBus())
    locator.accepted = "补给兑换·II"
    assert await locator.locate(frame(13), "opsi.summary-ready") is not None
    assert locator.accepted is None
    assert await locator.locate(frame(14), "opsi.next") is None
    assert await locator.locate(frame(15), "opsi.claim") is not None
    ocr.mode = "confirmation"
    assert await locator.locate(frame(16), "opsi.summary-ready") is None
    assert await locator.locate(frame(17), "opsi.exchange-confirm") is not None
    ocr.amount = "2001"
    assert await locator.locate(frame(18), "opsi.exchange-confirm") is None
    ocr.amount, ocr.item = "2000", "特别兑换凭证"
    assert await locator.locate(frame(19), "opsi.exchange-confirm") is None
    ocr.mode = "reward"
    assert await locator.locate(frame(20), "opsi.item-continue") is not None
    assert await locator.locate(frame(21), "opsi.summary-ready") is None
    ocr.mode, ocr.titles = "summary", ["普通作战：仲裁机关"]
    assert await locator.locate(frame(22), "opsi.summary-ready") is not None
    assert locator.completed == 1

    for filtered in (False, True):
        locator = create_opsi_locator(task.parameters, ocr, EventBus())
        locator.only_excluded = filtered
        ocr.mode, ocr.titles = "board", ["港口防御•1"]
        assert await locator.locate(frame(23), "opsi.accept") is not None
        ocr.mode, ocr.titles = "summary", ["港口防御·III", "普通作战：仲裁机关"]
        confirmed = await locator.locate(frame(24), "opsi.summary-ready")
        assert (confirmed is not None) == filtered

    locator = create_opsi_locator(task.parameters, ocr, EventBus())
    locator.only_excluded, locator.accepted = True, "商船护卫·I"
    ocr.titles = ["商船护卫·III", "商船护卫·IV", "普通作战：仲裁机关"]
    assert await locator.locate(frame(25), "opsi.summary-ready") is None

    locator = create_opsi_locator(task.parameters, ocr, EventBus())
    ocr.mode, ocr.titles = "summary", ["海域探索·I", "普通作战：仲裁机关"]
    ocr.row_actions = {"海域探索·I": "领取"}
    assert await locator.locate(frame(26), "opsi.claim") is not None
    ocr.mode, ocr.amount, ocr.item = "confirmation", "10", "特别兑換凭证"
    assert await locator.locate(frame(27), "opsi.exchange-confirm") is not None
    ocr.amount = "11"
    assert await locator.locate(frame(28), "opsi.exchange-confirm") is None
    ocr.amount, ocr.item = "10", "作战补给凭证"
    assert await locator.locate(frame(29), "opsi.exchange-confirm") is None
    print("OpSi navigation check passed")


if __name__ == "__main__":
    asyncio.run(check_opsi_navigation())
