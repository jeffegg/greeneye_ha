"""Helpers that combine stored options with what the monitor reports."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor.const import DEVICE_CLASS_UNITS

from .const import (
    CONF_CHANNEL_NAMES,
    CONF_ENABLED_CHANNELS,
    CONF_ENABLED_PULSE,
    CONF_ENABLED_TEMPS,
    CONF_PULSE,
    CONF_PULSE_DEVICE_CLASS,
    CONF_PULSE_NAME,
    CONF_PULSE_PER_PULSE,
    CONF_PULSE_TIME_UNIT,
    CONF_PULSE_UNIT,
    CONF_TEMP_NAMES,
)
from .monitor import GemMonitor

PULSE_DEVICE_CLASSES: dict[str, SensorDeviceClass] = {
    "water": SensorDeviceClass.WATER,
    "gas": SensorDeviceClass.GAS,
}


def enabled_channels(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Channel numbers (1-based) to expose.

    Until the user picks channels explicitly, expose the ones that have ever
    recorded something. That avoids dozens of dead entities for a GEM with only a
    few CTs installed (and for each GEM relayed through a DashBox).
    """
    configured = options.get(CONF_ENABLED_CHANNELS)
    if configured is not None:
        return sorted(int(n) for n in configured if 1 <= int(n) <= len(monitor.channels))
    limit = monitor.num_channels
    return [c.number for c in monitor.channels if c.number <= limit and c.has_activity]


def channel_name(number: int, options: dict[str, Any]) -> str:
    """Display name of a channel."""
    return options.get(CONF_CHANNEL_NAMES, {}).get(str(number)) or f"Channel {number}"


def enabled_pulses(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Pulse counter numbers (1-based) to expose."""
    configured = options.get(CONF_ENABLED_PULSE)
    if configured is not None:
        return sorted(int(n) for n in configured)
    return [p.number for p in monitor.pulses if p.pulses]


def pulse_options(number: int, options: dict[str, Any]) -> dict[str, Any]:
    """Pulse counter configuration with defaults applied."""
    stored = options.get(CONF_PULSE, {}).get(str(number), {})
    return {
        CONF_PULSE_NAME: stored.get(CONF_PULSE_NAME) or f"Pulse counter {number}",
        CONF_PULSE_UNIT: stored.get(CONF_PULSE_UNIT) or "pulses",
        CONF_PULSE_PER_PULSE: float(stored.get(CONF_PULSE_PER_PULSE) or 1.0),
        CONF_PULSE_TIME_UNIT: stored.get(CONF_PULSE_TIME_UNIT) or "s",
        CONF_PULSE_DEVICE_CLASS: stored.get(CONF_PULSE_DEVICE_CLASS) or "none",
    }


def pulse_device_class(conf: dict[str, Any]) -> SensorDeviceClass | None:
    """Return the device class only if the unit is valid for it."""
    device_class = PULSE_DEVICE_CLASSES.get(conf[CONF_PULSE_DEVICE_CLASS])
    if device_class is None:
        return None
    if conf[CONF_PULSE_UNIT] not in DEVICE_CLASS_UNITS.get(device_class, set()):
        return None
    return device_class


def enabled_temps(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Temperature sensor numbers (1-based) to expose."""
    configured = options.get(CONF_ENABLED_TEMPS)
    if configured is not None:
        return sorted(int(n) for n in configured)
    return [t.number for t in monitor.temperatures if t.value is not None]


def temp_name(number: int, options: dict[str, Any]) -> str:
    """Display name of a temperature sensor."""
    return options.get(CONF_TEMP_NAMES, {}).get(str(number)) or f"Temperature {number}"
