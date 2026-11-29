"""Connectivity sensor for the device link."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import GemHubEntity
from .hub import GemConfigEntry


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the connectivity sensor."""
    async_add_entities([GemConnectionSensor(entry.runtime_data)])


class GemConnectionSensor(GemHubEntity, BinarySensorEntity):
    """On while a TCP connection with the device is open."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Connection"

    def __init__(self, hub) -> None:
        super().__init__(hub, "connection")

    @property
    def is_on(self) -> bool:
        return self.hub.connected
