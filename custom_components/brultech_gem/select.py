"""Packet format setting."""

from __future__ import annotations

from siobrultech_protocols.gem.packets import PacketFormatType

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import api
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import GemMonitor

FORMATS: dict[str, PacketFormatType] = {
    "BIN48-NET-TIME": PacketFormatType.BIN48_NET_TIME,
    "BIN48-NET": PacketFormatType.BIN48_NET,
    "BIN48-ABS": PacketFormatType.BIN48_ABS,
    "BIN32-NET": PacketFormatType.BIN32_NET,
    "BIN32-ABS": PacketFormatType.BIN32_ABS,
}
_BY_TYPE = {value: key for key, value in FORMATS.items()}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the packet format select for controllable monitors."""
    hub = entry.runtime_data

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        if hub.control_endpoint(monitor.serial) is not None:
            async_add_entities([GemPacketFormatSelect(hub, monitor)])

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


class GemPacketFormatSelect(GemEntity, SelectEntity):
    """Primary packet format of the GEM."""

    _attr_name = "Packet format"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_options = list(FORMATS)

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "packet_format")

    @property
    def available(self) -> bool:
        return super().available and self.monitor.settings is not None

    @property
    def current_option(self) -> str | None:
        settings = self.monitor.settings
        return _BY_TYPE.get(settings.packet_format) if settings else None

    async def async_select_option(self, option: str) -> None:
        """Send the new format and read the settings back."""
        await self.hub.async_call_api(self.monitor, api.set_packet_format, FORMATS[option])
        await self.hub.async_refresh_settings(self.monitor)
