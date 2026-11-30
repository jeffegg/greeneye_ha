"""Brultech GreenEye Monitor (GEM) and DashBox integration."""

from __future__ import annotations

import logging

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .const import DEVICE_TYPE_DASHBOX
from .entity import MANUFACTURER, hub_device_info
from .hub import GemConfigEntry, GemHub, settings_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
]


async def async_setup_entry(hass: HomeAssistant, entry: GemConfigEntry) -> bool:
    """Set up a GEM link or DashBox."""
    hub = GemHub(hass, entry)

    # The hub device must exist before child devices reference it via `via_device`.
    info = hub_device_info(hub)
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers=info["identifiers"],
        manufacturer=MANUFACTURER,
        model=info.get("model"),
        name=entry.title,
        configuration_url=info.get("configuration_url"),
    )

    await hub.async_start()
    entry.runtime_data = hub
    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        await hub.async_stop()
        raise
    _LOGGER.debug(
        "Set up %s %s in %s mode",
        "DashBox" if hub.device_type == DEVICE_TYPE_DASHBOX else "GEM",
        hub.host,
        hub.mode,
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GemConfigEntry) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: GemConfigEntry) -> None:
    """Forget the remembered settings of a removed entry."""
    await settings_store(hass, entry.entry_id).async_remove()
