"""Diagnostics for the Brultech GEM integration."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST
from homeassistant.core import HomeAssistant

from .const import CONF_CONTROL_HOST
from .hub import GemConfigEntry
from .monitor import GemMonitor
from .settings import enabled_channels, main_channel, merged_specs

TO_REDACT = {CONF_HOST, CONF_CONTROL_HOST}


def _monitor_summary(monitor: GemMonitor, options: dict[str, Any]) -> dict[str, Any]:
    packet = monitor.last_packet
    return {
        "serial": monitor.serial,
        "available": monitor.available,
        "packet_format": getattr(monitor.packet_format, "name", None),
        "packets_received": monitor.packets,
        "packet_interval": monitor.packet_interval,
        "rejected_samples": monitor.rejected_samples,
        "settings_from_cache": monitor.settings is None and monitor.cached is not None,
        "voltage": monitor.voltage,
        "num_channels": monitor.num_channels,
        "has_polarized": monitor.has_polarized,
        "settings_known": monitor.settings is not None,
        "enabled_channels": enabled_channels(monitor, options),
        "merged_channels": [
            {"channels": list(spec.numbers), "name": spec.name}
            for spec in merged_specs(monitor, options)
        ],
        "main_channel": main_channel(monitor, options),
        "channels": [
            {
                "number": channel.number,
                "absolute_ws": channel.absolute_ws,
                "polarized_ws": channel.polarized_ws,
                "amps": channel.amps,
                "watts": channel.watts,
                "net_metering": channel.net_metering,
                "ct_type": channel.ct_type,
                "ct_range": channel.ct_range,
                "seen_active": channel.seen_active,
            }
            for channel in monitor.channels
        ],
        "pulses": [pulse.pulses for pulse in monitor.pulses],
        "temperatures": [temp.value for temp in monitor.temperatures],
        "last_packet": None if packet is None else _packet_dict(packet),
    }


def _packet_dict(packet: Any) -> dict[str, Any]:
    return {
        "format": packet.packet_format.name,
        "device_id": packet.device_id,
        "serial_number": packet.serial_number,
        "seconds": packet.seconds,
        "voltage": packet.voltage,
        "absolute_watt_seconds": list(packet.absolute_watt_seconds),
        "polarized_watt_seconds": (
            list(packet.polarized_watt_seconds) if packet.polarized_watt_seconds else None
        ),
        "currents": list(packet.currents) if packet.currents else None,
        "pulse_counts": list(packet.pulse_counts),
        "temperatures": list(packet.temperatures),
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GemConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    hub = entry.runtime_data
    return {
        "entry": {
            "data": async_redact_data(dict(entry.data), TO_REDACT),
            "options": async_redact_data(dict(entry.options), TO_REDACT),
        },
        "connected": hub.connected,
        "monitors": [
            _monitor_summary(monitor, hub.monitor_options(serial))
            for serial, monitor in sorted(hub.monitors.items())
        ],
    }
