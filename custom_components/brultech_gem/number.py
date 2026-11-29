"""Packet send interval setting."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import api
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import GemMonitor


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the packet interval number for controllable monitors."""
    hub = entry.runtime_data

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        if hub.control_endpoint(monitor.serial) is not None:
            async_add_entities([GemPacketIntervalNumber(hub, monitor)])

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


class GemPacketIntervalNumber(GemEntity, NumberEntity):
    """How often the GEM sends a packet."""

    _attr_name = "Packet send interval"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_entity_category = EntityCategory.CONFIG
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_native_min_value = 1
    _attr_native_max_value = 255
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "packet_interval")

    @property
    def available(self) -> bool:
        return super().available and self.monitor.settings is not None

    @property
    def native_value(self) -> float | None:
        settings = self.monitor.settings
        return settings.packet_send_interval if settings else None

    async def async_set_native_value(self, value: float) -> None:
        """Send the new interval and read the settings back."""
        await self.hub.async_call_api(self.monitor, api.set_packet_send_interval, int(value))
        await self.hub.async_refresh_settings(self.monitor)
