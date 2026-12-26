from __future__ import annotations

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict
from thebridge_core.contracts import Frame, Match, Rect
from thebridge_core.events import EventBus

from thebridge.builtin.text_locator.plugin import TextLocator, TextRule
from thebridge.vision import TextBox, TextOcrService

from .common import split_parameters

CommissionCategory = Literal["urgent", "daily"]
RewardKind = Literal["gem", "cognitive_chip", "oil", "cube"]
PriorityRule = Literal["night_long", "gem", "cognitive_chip", "oil", "cube", "shortest"]
CN_TIMEZONE = timezone(timedelta(hours=8))
DEFAULT_PRIORITY: tuple[PriorityRule, ...] = (
    "gem",
    "night_long",
    "cognitive_chip",
    "oil",
    "cube",
    "shortest",
)


class CommissionConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    priority: tuple[PriorityRule, ...] = DEFAULT_PRIORITY
    exclude_patterns: tuple[re.Pattern[str], ...] = ()


@dataclass(frozen=True, slots=True)
class CommissionCandidate:
    title: str
    box: Rect
    category: CommissionCategory
    duration_minutes: int
    rewards: frozenset[RewardKind] = frozenset()
    confidence: float = 1.0


def parse_duration_minutes(text: str) -> int | None:
    match = re.fullmatch(r"(\d{1,2}):(\d{2}):(\d{2})[.,]?", text)
    if match is None:
        return None
    hours, minutes, seconds = int(match[1]), int(match[2]), int(match[3])
    return hours * 60 + minutes + (1 if seconds > 0 else 0)


def infer_rewards(title: str, row_texts: Sequence[str]) -> frozenset[RewardKind]:
    rewards: set[RewardKind] = set()
    # Only the 6 BIW/NYB escort commissions (要员护卫/度假护卫/巡视护卫) can drop gems.
    if any(keyword in title for keyword in ("要员护卫", "度假护卫", "巡视护卫", "钻石")):
        rewards.add("gem")
    if any(
        keyword in title
        for keyword in ("战术研发", "航行训练", "防卫巡逻", "浮标检查", "觉醒", "心智")
    ):
        rewards.add("cognitive_chip")
    if (
        any(keyword in title for keyword in ("资源开发", "油田", "燃料", "保卫运输部队", "歼灭敌"))
        or any(re.search(r"(?i)(?:^|[^a-z])(?:BIW|NYB)", token) for token in (title, *row_texts))
        or any(re.fullmatch(r"(?i)o[i1l]l", token) for token in row_texts)
    ):
        rewards.add("oil")
    if any(
        keyword in title
        for keyword in ("日常资源开发", "高阶战术研发", "演习", "解救商船", "敌袭", "魔方")
    ):
        rewards.add("cube")
    return frozenset(rewards)


def available_fleets(texts: Sequence[tuple[TextBox, str]]) -> int | None:
    labels = [box for box, text in texts if text == "可派出舰队"]
    if len(labels) != 1:
        return None
    label = labels[0].box
    counts = [
        int(match[1])
        for box, text in texts
        if (match := re.fullmatch(r"(\d+)/(\d+)", text))
        and box.box.left > label.right
        and min(box.box.bottom, label.bottom) > max(box.box.top, label.top)
    ]
    return counts[0] if len(counts) == 1 else None


def quick_claim_button(texts: Sequence[tuple[TextBox, str]]) -> TextBox | None:
    """Locate the right-column yellow 完成 button on the home quick-drawer.

    Ignores the static `[ 完成 N ]` status label sitting above `[ 进行 M ]`.
    """
    if not any(text == "海军食堂" for _, text in texts):
        return None
    if any(re.search(r"获得道.?|委托成功", text) for _, text in texts):
        return None
    headers = [box.box for box, text in texts if text == "军事委托"]
    if len(headers) != 1:
        return None
    header = headers[0]
    header_h = max(header.bottom - header.top, 1)
    band_top = header.top - header_h
    band_bottom = header.bottom + 3 * header_h
    progress = [
        box
        for box, text in texts
        if re.fullmatch(r"进行\d*", text) and band_top <= box.box.center.y <= band_bottom
    ]
    if not progress:
        return None
    min_left = max(
        max(item.box.right for item in progress),
        header.right + (header.right - header.left),
    )
    buttons = [
        box
        for box, text in texts
        if text == "完成"
        and box.box.left > min_left
        and band_top <= box.box.center.y <= band_bottom
    ]
    buttons.sort(key=lambda item: (item.box.top, item.box.left))
    return buttons[0] if buttons else None


def commission_candidates(
    texts: Sequence[tuple[TextBox, str]],
    category: CommissionCategory,
    exclude_patterns: Sequence[re.Pattern[str]] = (),
) -> tuple[CommissionCandidate, ...]:
    # Detail drawer is open when 队伍需求 / 推荐 / 开始 are visible; wait for list view.
    if any(text in {"队伍需求", "推荐", "开始"} for _, text in texts):
        return ()
    timers = sorted(
        (
            (box, minutes)
            for box, text in texts
            if (minutes := parse_duration_minutes(text)) is not None
        ),
        key=lambda item: item[0].box.top,
    )
    candidates: list[CommissionCandidate] = []
    for timer_box, duration in timers:
        th = max(timer_box.box.bottom - timer_box.box.top, 1)
        # Skip in-progress rows that show 进行中 / 已完成 / 撤销 on the same horizontal band.
        band_top = timer_box.box.top - 4 * th
        band_bottom = timer_box.box.bottom + 2 * th
        band_texts = [
            text
            for box, text in texts
            if band_top <= box.box.center.y <= band_bottom
            and box.box.left > timer_box.box.left - 12 * th
        ]
        if any(marker in token for token in band_texts for marker in ("进行中", "已完成", "撤销")):
            continue
        # Title sits directly above the HH:MM:SS timer in the same column.
        titles = [
            (box, text)
            for box, text in texts
            if re.search(r"[\u4e00-\u9fff]{2,}", text)
            and text not in {"可派出舰队", "概率获取", "概率狭取", "每日", "紧急", "委托", "限时"}
            and abs(box.box.center.x - timer_box.box.center.x) <= 6 * th
            and 0 < timer_box.box.center.y - box.box.center.y <= 3.5 * th
        ]
        if not titles:
            continue
        title_box, title = min(
            titles, key=lambda item: timer_box.box.center.y - item[0].box.center.y
        )
        if any(pattern.search(title) for pattern in exclude_patterns):
            continue
        rewards = infer_rewards(title, band_texts)
        candidates.append(
            CommissionCandidate(
                title=title,
                box=title_box.box,
                category=category,
                duration_minutes=duration,
                rewards=rewards,
                confidence=title_box.confidence,
            )
        )
    return tuple(candidates)


def select_commission(
    candidates: Sequence[CommissionCandidate],
    priority: Sequence[PriorityRule],
    *,
    now: datetime | None = None,
) -> CommissionCandidate | None:
    if not candidates:
        return None
    current = now or datetime.now(CN_TIMEZONE)
    if current.tzinfo is None:
        raise ValueError("now must include timezone information")
    cn_hour = current.astimezone(CN_TIMEZONE).hour
    night = cn_hour >= 21 or cn_hour < 2

    def key(item: tuple[int, CommissionCandidate]) -> tuple[int, ...]:
        screen_order, candidate = item
        criteria: list[int] = []
        for rule in priority:
            if rule == "night_long":
                is_night_long = (
                    night and candidate.category == "urgent" and candidate.duration_minutes >= 360
                )
                criteria.append(0 if is_night_long else 1)
            elif rule == "shortest":
                criteria.append(candidate.duration_minutes)
            else:
                criteria.append(0 if rule in candidate.rewards else 1)
        category_rank = 0 if candidate.category == "urgent" else 1
        return category_rank, *criteria, screen_order

    return min(enumerate(candidates), key=key)[1]


class CommissionLocator(TextLocator):
    def __init__(
        self,
        ocr: TextOcrService,
        rules: dict[str, TextRule],
        config: CommissionConfig,
        events: EventBus,
    ) -> None:
        super().__init__(ocr, rules)
        self.config = config
        self.events = events

    async def locate(self, frame: Frame, locator_id: str) -> Match | None:
        if locator_id == "commission.quick-claim":
            button = quick_claim_button(await self.read_texts(frame))
            return None if button is None else Match(frame.id, button.box, button.confidence)
        if locator_id not in {
            "commission.full",
            "commission.select-urgent",
            "commission.select-daily",
        }:
            return await super().locate(frame, locator_id)

        texts = await self.read_texts(frame)
        fleets = available_fleets(texts)
        if fleets is None:
            return None
        if locator_id == "commission.full":
            if fleets != 0:
                return None
            label = next(box for box, text in texts if text == "可派出舰队")
            return Match(frame.id, label.box, label.confidence)
        if fleets <= 0:
            return None

        category: CommissionCategory = (
            "urgent" if locator_id == "commission.select-urgent" else "daily"
        )
        candidates = commission_candidates(texts, category, self.config.exclude_patterns)
        selected = select_commission(candidates, self.config.priority)
        if selected is None:
            return None
        self.events.emit(
            "bridge.commission.selected",
            "builtin.azurlane-cn",
            {
                "title": selected.title,
                "category": selected.category,
                "duration_minutes": selected.duration_minutes,
                "rewards": sorted(selected.rewards),
                "frame_id": frame.id,
            },
        )
        return Match(frame.id, selected.box, selected.confidence)


def create_commission_locator(
    parameters: Mapping[str, object],
    ocr: TextOcrService,
    events: EventBus,
) -> CommissionLocator:
    rules, options = split_parameters(parameters)
    config = CommissionConfig.model_validate(options)
    return CommissionLocator(ocr, rules, config, events)


async def check_commission_locator() -> None:
    from pathlib import Path

    import numpy as np
    from thebridge_core.dsl import load_task

    assert parse_duration_minutes("01:00:00.") == 60
    assert parse_duration_minutes("10:00:00") == 600
    assert parse_duration_minutes("120~200") is None

    assert infer_rewards("NYB要员护卫", ()) == frozenset({"gem", "oil"})
    assert infer_rewards("BIW度假护卫", ()) == frozenset({"gem", "oil"})
    assert infer_rewards("BIW装备运输", ()) == frozenset({"oil"})
    assert infer_rewards("装备运输", ("BIW", "01:00:00")) == frozenset({"oil"})
    assert infer_rewards("舰队护卫演习", ()) == frozenset({"cube"})
    assert "gem" not in infer_rewards("小型商船护卫", ())
    assert "gem" not in infer_rewards("初级矿脉护卫委托", ())

    box = Rect(0, 0, 10, 10)
    choices = (
        CommissionCandidate("日常资源开发IV", box, "daily", 120, frozenset({"oil"})),
        CommissionCandidate("紧急油田护卫", box, "urgent", 480, frozenset({"oil"})),
        CommissionCandidate("夜间战术研发", box, "urgent", 360, frozenset({"cognitive_chip"})),
        CommissionCandidate("高阶魔方解析", box, "urgent", 120, frozenset({"cube"})),
    )
    assert (
        select_commission(
            choices,
            ("night_long", "cognitive_chip", "oil"),
            now=datetime(2026, 8, 16, 22, tzinfo=CN_TIMEZONE),
        )
        == choices[2]
    )
    assert (
        select_commission(
            choices,
            ("cube", "shortest"),
            now=datetime(2026, 8, 16, 12, tzinfo=CN_TIMEZONE),
        )
        == choices[3]
    )
    night_choices = (
        CommissionCandidate(
            "前沿基地防卫巡逻", box, "urgent", 480, frozenset({"cognitive_chip", "oil"})
        ),
        CommissionCandidate("NYB度假护卫", box, "urgent", 240, frozenset({"gem", "oil"})),
    )
    assert (
        select_commission(
            night_choices,
            DEFAULT_PRIORITY,
            now=datetime(2026, 8, 16, 22, tzinfo=CN_TIMEZONE),
        )
        == night_choices[1]
    )

    class FakeOcr:
        def __init__(self, fleets: str = "4/4") -> None:
            self.fleets = fleets

        async def read(self, frame: Frame) -> tuple[TextBox, ...]:
            return (
                TextBox("委托", Rect(320, 40, 420, 100), 1.0),
                TextBox("可派出舰队", Rect(2300, 45, 2550, 95), 1.0),
                TextBox(self.fleets, Rect(2680, 45, 2790, 95), 1.0),
                TextBox("高阶自主训练", Rect(1160, 285, 1460, 335), 1.0),
                TextBox("10:00:00", Rect(1230, 405, 1450, 450), 1.0),
                TextBox("日常资源开发IV", Rect(1140, 645, 1450, 695), 1.0),
                TextBox("02:00:00", Rect(1240, 775, 1470, 825), 1.0),
                TextBox("OIL", Rect(2180, 720, 2240, 760), 1.0),
                TextBox("高阶战术研发I", Rect(1150, 1380, 1470, 1430), 1.0),
                TextBox("01:00:00", Rect(1240, 1500, 1470, 1550), 1.0),
            )

    task = load_task(Path(__file__).with_name("tasks") / "daily-commission.yaml")
    frame = Frame(1, np.zeros((2136, 3200, 3), dtype=np.uint8))

    locator = create_commission_locator(task.parameters, FakeOcr("4/4"), EventBus())
    selected = await locator.locate(frame, "commission.select-daily")
    # cognitive_chip (高阶战术研发I) ranks ahead of oil, and 自主训练 is excluded.
    assert selected is not None and selected.box == Rect(1150, 1380, 1470, 1430)
    assert await locator.locate(frame, "commission.full") is None

    full_locator = create_commission_locator(task.parameters, FakeOcr("0/4"), EventBus())
    assert await full_locator.locate(frame, "commission.full") is not None
    assert await full_locator.locate(frame, "commission.select-daily") is None

    # Quick-drawer regression: ignore static `[ 完成 N ]` counter label above `[ 进行 M ]`.
    drawer_base = [
        (TextBox("海军食堂", Rect(220, 560, 440, 620), 1.0), "海军食堂"),
        (TextBox("军事委托", Rect(205, 760, 435, 815), 1.0), "军事委托"),
        (TextBox("完成", Rect(615, 785, 715, 825), 1.0), "完成"),
        (TextBox("进行", Rect(615, 840, 715, 880), 1.0), "进行"),
    ]
    claim_btn = quick_claim_button(
        [*drawer_base, (TextBox("完成", Rect(1100, 815, 1210, 860), 1.0), "完成")]
    )
    assert claim_btn is not None and claim_btn.box == Rect(1100, 815, 1210, 860)
    assert quick_claim_button(drawer_base) is None

    # Urgent-list regression: ignore left-column `限时` expiration countdown badge.
    urgent_texts = [
        (TextBox("限时", Rect(340, 1400, 465, 1445), 1.0), "限时"),
        (TextBox("17:02:27", Rect(360, 1480, 560, 1525), 1.0), "17:02:27"),
        (TextBox("BIW装备运输", Rect(1140, 1300, 1460, 1350), 1.0), "BIW装备运输"),
        (TextBox("01:00:00", Rect(1230, 1410, 1450, 1455), 1.0), "01:00:00"),
    ]
    urgent_found = commission_candidates(urgent_texts, "urgent")
    assert len(urgent_found) == 1 and urgent_found[0].title == "BIW装备运输"
    print("Commission locator check passed")


if __name__ == "__main__":
    asyncio.run(check_commission_locator())
