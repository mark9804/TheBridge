from __future__ import annotations

from collections.abc import Mapping, Sequence

from thebridge_core.contracts import Frame, Match

from thebridge.builtin.text_locator.plugin import TextRule, parse_text_rules
from thebridge.vision import TextBox


def split_parameters(
    parameters: Mapping[str, object],
) -> tuple[dict[str, TextRule], dict[str, object]]:
    rules = parse_text_rules(parameters.get("locators", {}))
    options = {key: value for key, value in parameters.items() if key != "locators"}
    return rules, options


def unique_match(frame: Frame, boxes: Sequence[TextBox]) -> Match | None:
    if len(boxes) != 1:
        return None
    selected = boxes[0]
    return Match(frame.id, selected.box, selected.confidence)
