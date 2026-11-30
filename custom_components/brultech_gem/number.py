"""Packet send interval and per-channel CT settings."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import api
from .const import CONF_EXTRA_SENSORS
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import GemMonitor
from .settings import channel_name, exposed_channels


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the settings numbers for controllable monitors."""
    hub = entry.runtime_data

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        if hub.control_endpoint(monitor.serial) is None:
            return
        options = hub.monitor_options(monitor.serial)
        entities: list[NumberEntity] = [GemPacketIntervalNumber(hub, monitor)]
        for number in exposed_channels(monitor, options):
            name = channel_name(number, options)
            entities.append(GemCtTypeNumber(hub, monitor, number, name))
            entities.append(GemCtRangeNumber(hub, monitor, number, name))
        async_add_entities(entities)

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


class _CtNumber(GemEntity, NumberEntity):
    """Base for per-channel CT settings (hidden by default)."""

    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = 0

    def __init__(
        self, hub: GemHub, monitor: GemMonitor, number: int, name: str, key: str, suffix: str
    ) -> None:
        super().__init__(hub, monitor, f"ch{number}_{key}")
        self.number = number
        self._attr_name = f"{name} {suffix}"
        self._attr_entity_registry_enabled_default = bool(
            hub.entry.options.get(CONF_EXTRA_SENSORS)
        )

    @property
    def available(self) -> bool:
        return super().available and self.monitor.settings is not None

    @property
    def _channel_value(self) -> int | None:
        raise NotImplementedError

    @property
    def native_value(self) -> float | None:
        return self._channel_value

    async def _send(self, value: int) -> None:
        raise NotImplementedError

    async def async_set_native_value(self, value: float) -> None:
        """Send the new value and read the settings back."""
        await self._send(int(value))
        await self.hub.async_refresh_settings(self.monitor)


class GemCtTypeNumber(_CtNumber):
    """CT type code of a channel."""

    _attr_native_max_value = 255

    def __init__(self, hub, monitor, number, name) -> None:
        super().__init__(hub, monitor, number, name, "ct_type", "CT type")

    @property
    def _channel_value(self) -> int | None:
        return self.monitor.channels[self.number - 1].ct_type

    async def _send(self, value: int) -> None:
        await self.hub.async_call_api(self.monitor, api.set_ct_type, self.number, value)


class GemCtRangeNumber(_CtNumber):
    """CT range code of a channel."""

    _attr_native_max_value = 15

    def __init__(self, hub, monitor, number, name) -> None:
        super().__init__(hub, monitor, number, name, "ct_range", "CT range")

    @property
    def _channel_value(self) -> int | None:
        return self.monitor.channels[self.number - 1].ct_range

    async def _send(self, value: int) -> None:
        await self.hub.async_call_api(self.monitor, api.set_ct_range, self.number, value)
