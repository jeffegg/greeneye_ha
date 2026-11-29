"""Command buttons for a GEM."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import api
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import GemMonitor


@dataclass(frozen=True, kw_only=True)
class GemButtonDescription(ButtonEntityDescription):
    """Describes a GEM button."""

    press_fn: Callable[[GemHub, GemMonitor], Awaitable[Any]]


async def _sync_time(hub: GemHub, monitor: GemMonitor) -> None:
    await hub.async_call_api(monitor, api.set_date_and_time, dt_util.now())


async def _reset_all(hub: GemHub, monitor: GemMonitor) -> None:
    await hub.async_call_api(monitor, api.reset_counters, pulse_only=False)


async def _reset_pulse(hub: GemHub, monitor: GemMonitor) -> None:
    await hub.async_call_api(monitor, api.reset_counters, pulse_only=True)


async def _read_settings(hub: GemHub, monitor: GemMonitor) -> None:
    await hub.async_refresh_settings(monitor)


BUTTONS = (
    GemButtonDescription(
        key="sync_time",
        name="Synchronize clock",
        entity_category=EntityCategory.CONFIG,
        press_fn=_sync_time,
    ),
    GemButtonDescription(
        key="read_settings",
        name="Read settings",
        entity_category=EntityCategory.DIAGNOSTIC,
        press_fn=_read_settings,
    ),
    GemButtonDescription(
        key="reset_all",
        name="Reset all counters",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        press_fn=_reset_all,
    ),
    GemButtonDescription(
        key="reset_pulse",
        name="Reset pulse counters",
        entity_category=EntityCategory.CONFIG,
        entity_registry_enabled_default=False,
        press_fn=_reset_pulse,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add buttons for every controllable monitor."""
    hub = entry.runtime_data

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        if hub.control_endpoint(monitor.serial) is None:
            return
        async_add_entities(GemButton(hub, monitor, desc) for desc in BUTTONS)

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


class GemButton(GemEntity, ButtonEntity):
    """Button sending a command to the GEM."""

    entity_description: GemButtonDescription

    def __init__(self, hub: GemHub, monitor: GemMonitor, desc: GemButtonDescription) -> None:
        super().__init__(hub, monitor, desc.key)
        self.entity_description = desc

    async def async_press(self) -> None:
        """Run the command."""
        await self.entity_description.press_fn(self.hub, self.monitor)
