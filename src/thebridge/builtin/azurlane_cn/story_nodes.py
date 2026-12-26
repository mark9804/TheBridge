from __future__ import annotations

import asyncio
import re
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from PIL import Image
from thebridge_core.contracts import Frame, Rect

from thebridge.vision import TextBox, TextOcrService

STORY_CODE = re.compile(r"(?:EP(?:[A-Z]|\d+)|EX|SP)-\d+", re.I)


@dataclass(frozen=True, slots=True)
class StoryNode:
    label: str
    box: Rect
    icon_box: Rect
    completed: bool
    locked: bool
    gold_fraction: float


def parse_story_progress(texts: Sequence[tuple[TextBox, str]]) -> tuple[int, int] | None:
    counts = []
    for _, text in texts:
        match = re.fullmatch(r"已完成阶段[:：](\d+)/(\d+)(?:已领取)?", text)
        if match:
            counts.append(tuple(map(int, match.groups())))
    if len(counts) != 1:
        return None
    completed, total = counts[0]
    return (completed, total) if 0 <= completed <= total and total > 0 else None


async def read_story_progress(
    frame: Frame,
    texts: Sequence[tuple[TextBox, str]],
    ocr: TextOcrService,
) -> tuple[int, int] | None:
    anchors = [item.box for item, text in texts if "已完成阶段" in text]
    if len(anchors) > 1:
        return None
    if len(anchors) == 1:
        box = anchors[0]
        margin = round((box.bottom - box.top) * 0.4)
        left, right = max(0, box.left - margin), min(frame.width, box.right + margin)
        top, bottom = max(0, box.top - margin), min(frame.height, box.bottom + margin)
    elif any(text.endswith("剧情") or text == "剧情模式" for _, text in texts):
        # Bright wave backgrounds can garble the bottom-right counter in full-frame OCR.
        left, right = round(frame.width * 0.78), round(frame.width * 0.97)
        top, bottom = round(frame.height * 0.91), round(frame.height * 0.99)
    else:
        return None
    crop = Image.fromarray(frame.image[top:bottom, left:right, ::-1])
    enlarged = crop.resize((crop.width * 3, crop.height * 3), Image.Resampling.LANCZOS)
    local = Frame(-(frame.id or 1), np.ascontiguousarray(np.asarray(enlarged)[:, :, ::-1]))
    # Full-frame OCR confuses the narrow yellow 7 with 1 on this counter.
    text = "".join(re.sub(r"\s+", "", item.text) for item in await ocr.read(local))
    if not anchors and "已完成阶段" not in text:
        return None
    counts = re.findall(r"(\d+)/(\d+)", text)
    if len(counts) != 1:
        return None
    completed, total = map(int, counts[0])
    return (completed, total) if 0 <= completed <= total and total > 0 else None


def find_story_nodes(
    frame: Frame,
    texts: Sequence[tuple[TextBox, str]],
    *,
    progress: tuple[int, int] | None = None,
) -> tuple[StoryNode, ...]:
    if progress is None and parse_story_progress(texts) is None:
        return ()
    anchors = [box.box for box, text in texts if re.search(r"STOR|TORY", text, re.I)]
    nodes = []
    for item, label in texts:
        box = item.box
        height = box.bottom - box.top
        if not 0.18 * frame.height <= box.center.y <= 0.85 * frame.height:
            continue
        if len(re.findall(r"[\u4e00-\u9fff]", label)) < 2 or box.right - box.left < 2 * height:
            continue
        nearby = [
            anchor
            for anchor in anchors
            if abs(anchor.left - box.left) <= height
            and 0 < box.center.y - anchor.center.y <= 2.5 * height
        ]
        if len(nearby) == 1:
            header_left = nearby[0].left
        elif not nearby and STORY_CODE.match(label):
            # Some backgrounds make STORY unreadable while the full episode ID survives.
            header_left = box.left
        else:
            continue
        # The fixed STORY header stays in place while long node titles scroll.
        left = round(header_left - 4 * height)
        right = round(header_left - 0.3 * height)
        top = round(box.center.y - 1.5 * height)
        bottom = round(box.center.y + 1.5 * height)
        if left < 0 or top < 0 or right > frame.width or bottom > frame.height:
            continue
        icon = Rect(left, top, right, bottom)
        pixels = frame.image[top:bottom, left:right].astype(np.int16)
        ih, iw = pixels.shape[:2]
        core = pixels[ih // 4 : (3 * ih) // 4, iw // 4 : (3 * iw) // 4]
        if core.size == 0:
            continue
        blue, green, red = core[:, :, 0], core[:, :, 1], core[:, :, 2]
        gold = (red > 150) & (green > 110) & (blue < 150)
        gold &= (red - blue > 50) & (green - blue > 35)
        fraction = float(gold.mean())
        white = (core.min(axis=2) > 210) & (np.ptp(core, axis=2) < 45)
        white_fraction = float(white.mean())
        completed = fraction >= 0.08 and fraction > white_fraction
        if not completed and white_fraction < 0.025:
            continue
        locked = re.search(r"完成[A-Z]", label, re.I) is not None
        nodes.append(StoryNode(label, box, icon, completed, locked, fraction))
    return tuple(sorted(nodes, key=lambda node: (node.box.left, node.box.top)))


def check_story_nodes() -> None:
    def text(value: str, box: Rect) -> tuple[TextBox, str]:
        return TextBox(value, box, 1.0), value

    for scale in (1, 2):

        def rect(left: int, top: int, right: int, bottom: int, factor: int = scale) -> Rect:
            return Rect(left * factor, top * factor, right * factor, bottom * factor)

        pixels = np.zeros((600 * scale, 1000 * scale, 3), dtype=np.uint8)
        texts = [text("已完成阶段：1/26", rect(800, 560, 950, 580))]
        for offset, label, color in (
            (0, "EP1-1已读剧情", (50, 210, 245)),
            (300, "-2滚动标题", (245, 245, 245)),
            (600, "完成EP1-2", (245, 245, 245)),
        ):
            texts.extend(
                [
                    text("STORY", rect(120 + offset, 260, 180 + offset, 275)),
                    text(label, rect(125 + offset, 290, 270 + offset, 310)),
                ]
            )
            pixels[280 * scale : 320 * scale, (65 + offset) * scale : (100 + offset) * scale] = (
                color
            )
        frame = Frame(1, pixels)
        nodes = find_story_nodes(frame, texts)
        assert parse_story_progress(texts) == (1, 26)
        assert [(node.completed, node.locked) for node in nodes] == [
            (True, False),
            (False, False),
            (False, True),
        ]
        assert [node.label for node in nodes if not node.completed and not node.locked] == [
            "-2滚动标题"
        ]
        # Explicit cropped progress works even when full-frame progress OCR is garbled.
        garbled = [text("已完成阶段：27/26", rect(800, 560, 950, 580)), *texts[1:]]
        assert find_story_nodes(frame, garbled) == ()
        assert len(find_story_nodes(frame, garbled, progress=(7, 26))) == 3

        for locked_label in ("＞完成EP1-2", "完成EX-1"):
            marked_lock = texts[:-1] + [text(locked_label, texts[-1][0].box)]
            assert find_story_nodes(frame, marked_lock)[-1].locked
        missing_header = [
            texts[0],
            text("人とOLS", texts[3][0].box),
            text("EP4-2吃什么？", texts[4][0].box),
        ]
        available = find_story_nodes(frame, missing_header)
        assert len(available) == 1 and not available[0].completed and not available[0].locked
        missing_header[-1] = text("无编号背景文字", texts[4][0].box)
        assert find_story_nodes(frame, missing_header) == ()
        clipped = [
            texts[0],
            text("STORY", rect(20, 260, 80, 275)),
            text("边缘标题", rect(25, 290, 170, 310)),
        ]
        assert find_story_nodes(frame, clipped) == ()
        assert find_story_nodes(Frame(2, np.zeros_like(pixels)), texts) == ()
        assert parse_story_progress(texts + [texts[0]]) is None
        assert parse_story_progress([text("已完成阶段：26/26已领取", rect(0, 0, 200, 20))]) == (
            26,
            26,
        )
        assert parse_story_progress([text("已完成阶段：27/26", rect(0, 0, 20, 20))]) is None
        two_row_pixels = np.zeros((600 * scale, 1000 * scale, 3), dtype=np.uint8)
        two_row_texts = [
            text("已完成阶段：1/36", rect(800, 560, 950, 580)),
            text("STORY", rect(350, 140, 410, 155)),
            text("EP1-1上行剧情", rect(355, 170, 500, 190)),
            text("STORY", rect(350, 400, 410, 415)),
            text("EP1-2下行剧情", rect(355, 430, 500, 450)),
        ]
        two_row_pixels[160 * scale : 200 * scale, 295 * scale : 330 * scale] = (245, 245, 245)
        two_row_pixels[420 * scale : 460 * scale, 295 * scale : 330 * scale] = (245, 245, 245)
        two_row_nodes = find_story_nodes(Frame(3, two_row_pixels), two_row_texts)
        assert [node.label for node in two_row_nodes] == ["EP1-1上行剧情", "EP1-2下行剧情"]
        # Orange background corners outside the diamond must not fake completion.
        orange_bg = np.full((600 * scale, 1000 * scale, 3), (40, 145, 220), dtype=np.uint8)
        orange_bg[275 * scale : 325 * scale, 50 * scale : 105 * scale] = (30, 30, 30)
        orange_bg[288 * scale : 312 * scale, 65 * scale : 90 * scale] = (245, 245, 245)
        orange_texts = [
            text("已完成阶段：5/36", rect(800, 560, 950, 580)),
            text("STORY", rect(120, 260, 180, 275)),
            text("EPS-2黑日辐射", rect(125, 290, 270, 310)),
        ]
        orange_nodes = find_story_nodes(Frame(4, orange_bg), orange_texts)
        assert len(orange_nodes) == 1 and not orange_nodes[0].completed
    print("Story node checks passed")


async def check_story_progress_reader() -> None:
    pixels = np.full((100, 300, 3), (20, 90, 180), dtype=np.uint8)
    frame = Frame(7, pixels)
    anchor = TextBox("已完成阶段：1/26", Rect(100, 60, 270, 80), 1.0)
    texts = ((anchor, anchor.text),)

    class Ocr:
        calls = 0

        async def read(self, local: Frame) -> tuple[TextBox, ...]:
            self.calls += 1
            assert local is not frame and local.id == -frame.id
            assert (local.width, local.height) == (558, 108)
            assert np.array_equal(local.image[30, 30], frame.image[60, 100])
            return (TextBox("7/26", Rect(1, 1, 30, 20), 1.0),)

    ocr = Ocr()
    assert await read_story_progress(frame, texts, ocr) == (7, 26)
    assert await read_story_progress(frame, (), ocr) is None
    assert await read_story_progress(frame, texts * 2, ocr) is None
    assert ocr.calls == 1

    class FallbackOcr:
        async def read(self, local: Frame) -> tuple[TextBox, ...]:
            return (TextBox("已完成阶段：22/36", Rect(1, 1, 60, 20), 1.0),)

    story_header = TextBox("致我的主角·剧情", Rect(20, 10, 120, 30), 1.0)
    assert await read_story_progress(
        frame, ((story_header, story_header.text),), FallbackOcr()
    ) == (
        22,
        36,
    )
    print("Story progress crop checks passed")


if __name__ == "__main__":
    check_story_nodes()
    asyncio.run(check_story_progress_reader())
