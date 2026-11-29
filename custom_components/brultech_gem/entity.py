"""Shared entity bases."""

from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DEVICE_TYPE_DASHBOX, DOMAIN
from .hub import GemHub
from .monitor import GemMonitor

MANUFACTURER = "Brultech Research"


def hub_device_info(hub: GemHub) -> DeviceInfo:
    """Device representing the connection itself (a GEM link or a DashBox)."""
    is_dashbox = hub.device_type == DEVICE_TYPE_DASHBOX
    return DeviceInfo(
        identifiers={(DOMAIN, hub.entry.entry_id)},
        manufacturer=MANUFACTURER,
        model="DashBox" if is_dashbox else "GreenEye Monitor (GEM) link",
        name=hub.entry.title,
        configuration_url=f"http://{hub.host}/" if is_dashbox else f"http://{hub.host}:8000/",
    )


class GemHubEntity(Entity):
    """Entity attached to the hub device."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: GemHub, key: str) -> None:
        self.hub = hub
        self._attr_unique_id = f"{hub.entry.entry_id}_hub_{key}"
        self._attr_device_info = hub_device_info(hub)

    async def async_added_to_hass(self) -> None:
        """Subscribe to hub updates."""
        self.async_on_remove(
            async_dispatcher_connect(self.hass, self.hub.signal_hub, self._handle_update)
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


class GemEntity(Entity):
    """Entity attached to one GEM (a device in the registry)."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, hub: GemHub, monitor: GemMonitor, key: str) -> None:
        self.hub = hub
        self.monitor = monitor
        self._attr_unique_id = f"{hub.entry.entry_id}_{monitor.serial}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{hub.entry.entry_id}_{monitor.serial}")},
            manufacturer=MANUFACTURER,
            model="GreenEye Monitor (GEM)",
            name=f"GEM {monitor.serial}",
            serial_number=str(monitor.serial),
            via_device=(DOMAIN, hub.entry.entry_id),
        )

    @property
    def available(self) -> bool:
        """Entities are available while the GEM keeps reporting."""
        return self.monitor.available

    async def async_added_to_hass(self) -> None:
        """Subscribe to monitor updates."""
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, self.hub.signal_update(self.monitor.serial), self._handle_update
            )
        )

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()
