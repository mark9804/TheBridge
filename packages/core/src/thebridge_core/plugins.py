from __future__ import annotations

from dataclasses import dataclass
from graphlib import TopologicalSorter
from importlib.metadata import entry_points
from typing import Any, Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field

from thebridge_core.artifacts import ArtifactRequirement, ArtifactStore
from thebridge_core.dsl import Identifier, ServiceName, TaskCatalog, TaskSpec
from thebridge_core.events import EventBus


class PluginSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Identifier
    version: str = Field(min_length=1)
    api: Literal[1] = 1
    provides: tuple[ServiceName, ...] = ()
    requires: tuple[ServiceName, ...] = ()
    artifacts: tuple[ArtifactRequirement, ...] = ()


class Plugin(Protocol):
    spec: PluginSpec
    config_model: type[BaseModel]

    async def activate(self, context: PluginContext, config: BaseModel) -> None: ...

    async def deactivate(self) -> None: ...


class PluginContext:
    def __init__(
        self,
        spec: PluginSpec,
        services: dict[str, Any],
        tasks: TaskCatalog,
        artifacts: ArtifactStore,
        events: EventBus,
    ) -> None:
        self.spec = spec
        self._services = services
        self.tasks = tasks
        self.artifacts = artifacts
        self.events = events
        self._provided: list[str] = []
        self._task_ids: list[str] = []

    def provide(self, name: str, service: Any) -> None:
        if name not in self.spec.provides:
            raise ValueError(f"plugin {self.spec.id} did not declare service {name}")
        if name in self._services:
            raise ValueError(f"service already exists: {name}")
        self._services[name] = service
        self._provided.append(name)

    def require(self, name: str) -> Any:
        if name not in self.spec.requires:
            raise ValueError(f"plugin {self.spec.id} did not declare dependency {name}")
        return self._services[name]

    def register_task(self, task: TaskSpec) -> None:
        self.tasks.add(task)
        self._task_ids.append(task.id)

    def close(self) -> None:
        for task_id in reversed(self._task_ids):
            self.tasks.remove(task_id)
        for name in reversed(self._provided):
            self._services.pop(name, None)


@dataclass(slots=True)
class RegisteredPlugin:
    plugin: Plugin
    raw_config: object | None = None
    config: BaseModel | None = None
    active: bool = False


class PluginHost:
    def __init__(
        self,
        tasks: TaskCatalog,
        artifacts: ArtifactStore,
        events: EventBus,
        services: dict[str, Any] | None = None,
    ) -> None:
        self.tasks = tasks
        self.artifacts = artifacts
        self.events = events
        self.services = services or {}
        self.plugins: dict[str, RegisteredPlugin] = {}
        self._contexts: dict[str, PluginContext] = {}
        self._activation_order: list[str] = []

    def register(self, plugin: Plugin, config: object | None = None) -> None:
        if plugin.spec.id in self.plugins:
            raise ValueError(f"duplicate plugin: {plugin.spec.id}")
        self.plugins[plugin.spec.id] = RegisteredPlugin(plugin=plugin, raw_config=config)

    def discover(self, configs: dict[str, object] | None = None) -> None:
        plugin_configs = configs or {}
        for entry_point in entry_points(group="thebridge.plugins"):
            factory = entry_point.load()
            plugin = factory()
            self.register(plugin, plugin_configs.get(plugin.spec.id))

    async def start(self, enabled: set[str]) -> None:
        if self._activation_order:
            raise RuntimeError("plugin host already started")

        unknown = enabled - self.plugins.keys()
        if unknown:
            raise ValueError(f"unknown plugins: {', '.join(sorted(unknown))}")

        providers: dict[str, set[str]] = {}
        for plugin_id, registered in self.plugins.items():
            for service in registered.plugin.spec.provides:
                providers.setdefault(service, set()).add(plugin_id)

        # Pull in unique providers to a fixed point so resolution does not depend on set order.
        selected = set(enabled)
        while True:
            added: set[str] = set()
            for plugin_id in selected:
                for service in self.plugins[plugin_id].plugin.spec.requires:
                    if service in self.services:
                        continue
                    candidates = providers.get(service, set())
                    if not candidates:
                        raise ValueError(f"missing service {service} for plugin {plugin_id}")
                    if len(candidates) == 1:
                        provider = next(iter(candidates))
                        if provider not in selected:
                            added.add(provider)
            if not added:
                break
            selected |= added

        active_providers: dict[str, str] = {}
        for plugin_id in selected:
            for service in self.plugins[plugin_id].plugin.spec.provides:
                if service in self.services or service in active_providers:
                    raise ValueError(f"duplicate active service provider: {service}")
                active_providers[service] = plugin_id

        graph: dict[str, set[str]] = {}
        for plugin_id in selected:
            deps: set[str] = set()
            for service in self.plugins[plugin_id].plugin.spec.requires:
                if service in self.services:
                    continue
                provider = active_providers.get(service)
                if provider is None:
                    raise ValueError(
                        f"ambiguous service provider for {plugin_id}: {service}; "
                        "enable exactly one provider"
                    )
                deps.add(provider)
            graph[plugin_id] = deps

        order = tuple(TopologicalSorter(graph).static_order())
        parsed_configs = {
            plugin_id: self.plugins[plugin_id].plugin.config_model.model_validate(
                {}
                if self.plugins[plugin_id].raw_config is None
                else self.plugins[plugin_id].raw_config
            )
            for plugin_id in order
        }

        try:
            for plugin_id in order:
                registered = self.plugins[plugin_id]
                missing = self.artifacts.missing(registered.plugin.spec.artifacts)
                if missing:
                    raise RuntimeError(
                        f"plugin {plugin_id} is missing artifacts: {', '.join(missing)}"
                    )
                context = PluginContext(
                    registered.plugin.spec,
                    self.services,
                    self.tasks,
                    self.artifacts,
                    self.events,
                )
                config = parsed_configs[plugin_id]
                activated = False
                try:
                    await registered.plugin.activate(context, config)
                    missing_provides = set(registered.plugin.spec.provides) - set(context._provided)
                    if missing_provides:
                        raise RuntimeError(
                            f"plugin {plugin_id} did not provide: "
                            f"{', '.join(sorted(missing_provides))}"
                        )
                    activated = True
                finally:
                    if not activated:
                        context.close()
                registered.config = config
                registered.active = True
                self._contexts[plugin_id] = context
                self._activation_order.append(plugin_id)
                self.events.emit("bridge.plugin.activated", plugin_id)
        except Exception:
            try:
                await self.stop()
            except Exception as cleanup_error:
                self.events.emit(
                    "bridge.plugin.cleanup-failed",
                    "plugin-host",
                    {"error": str(cleanup_error)},
                )
            raise

    async def stop(self) -> None:
        first_error: Exception | None = None
        while self._activation_order:
            plugin_id = self._activation_order.pop()
            registered = self.plugins[plugin_id]
            context = self._contexts.pop(plugin_id)
            try:
                await registered.plugin.deactivate()
            except Exception as exc:
                first_error = first_error or exc
            finally:
                context.close()
                registered.config = None
                registered.active = False
                self.events.emit("bridge.plugin.deactivated", plugin_id)
        if first_error is not None:
            raise first_error
