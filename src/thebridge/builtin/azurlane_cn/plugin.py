from __future__ import annotations

from collections.abc import Callable, Mapping
from importlib.resources import files
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict
from thebridge_core.contracts import LocatorService
from thebridge_core.dsl import parse_task
from thebridge_core.plugins import PluginContext, PluginSpec

from .academy_locator import create_academy_locator
from .campaign import create_campaign_locator
from .commission_locator import create_commission_locator
from .event_locator import create_event_locator
from .exercise_locator import create_exercise_locator
from .opsi_locator import create_opsi_locator
from .rewards_locator import create_rewards_locator
from .story_locator import create_story_locator


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _LocatorFactory:
    def __init__(
        self,
        builder: Callable[[Mapping[str, object], Mapping[str, Any]], LocatorService],
    ) -> None:
        self._builder = builder

    def create(
        self,
        parameters: Mapping[str, object],
        services: Mapping[str, Any],
    ) -> LocatorService:
        return self._builder(parameters, services)


class AzurLaneCnPlugin:
    spec = PluginSpec(
        id="builtin.azurlane-cn",
        version="0.1.0",
        api=1,
        requires=(),
        provides=(
            "azurlane-cn.academy-locator@1",
            "azurlane-cn.campaign-locator@1",
            "azurlane-cn.commission-locator@1",
            "azurlane-cn.exercise-locator@1",
            "azurlane-cn.opsi-locator@1",
            "azurlane-cn.rewards-locator@1",
            "azurlane-cn.event-locator@1",
            "azurlane-cn.story-locator@1",
        ),
    )
    config_model = Config

    async def activate(self, context: PluginContext, config: Config) -> None:
        del config
        context.provide(
            "azurlane-cn.academy-locator@1",
            _LocatorFactory(
                lambda params, services: create_academy_locator(
                    params, services["vision.text@1"], context.events
                )
            ),
        )
        context.provide(
            "azurlane-cn.campaign-locator@1",
            _LocatorFactory(
                lambda params, services: create_campaign_locator(params, services["vision.text@1"])
            ),
        )
        context.provide(
            "azurlane-cn.commission-locator@1",
            _LocatorFactory(
                lambda params, services: create_commission_locator(
                    params, services["vision.text@1"], context.events
                )
            ),
        )
        context.provide(
            "azurlane-cn.exercise-locator@1",
            _LocatorFactory(
                lambda params, services: create_exercise_locator(params, services["vision.text@1"])
            ),
        )
        context.provide(
            "azurlane-cn.opsi-locator@1",
            _LocatorFactory(
                lambda params, services: create_opsi_locator(
                    params, services["vision.text@1"], context.events
                )
            ),
        )
        context.provide(
            "azurlane-cn.rewards-locator@1",
            _LocatorFactory(
                lambda params, services: create_rewards_locator(params, services["vision.text@1"])
            ),
        )
        context.provide(
            "azurlane-cn.event-locator@1",
            _LocatorFactory(
                lambda params, services: create_event_locator(
                    params,
                    services["vision.text@1"],
                    services["azurlane-cn.map-observer@1"],
                    context.events,
                )
            ),
        )
        context.provide(
            "azurlane-cn.story-locator@1",
            _LocatorFactory(
                lambda params, services: create_story_locator(
                    params, services["vision.text@1"], context.events
                )
            ),
        )
        task_directory = files(__package__).joinpath("tasks")
        for task_file in sorted(task_directory.iterdir(), key=lambda item: item.name):
            if task_file.name.endswith(".yaml"):
                context.register_task(
                    parse_task(yaml.safe_load(task_file.read_text(encoding="utf-8")))
                )

    async def deactivate(self) -> None:
        return None


def create_plugin() -> AzurLaneCnPlugin:
    return AzurLaneCnPlugin()
