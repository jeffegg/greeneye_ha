"""Helpers that combine stored options with what the monitor reports."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.components.sensor.const import DEVICE_CLASS_UNITS

from .const import (
    CONF_CHANNEL_NAMES,
    CONF_ENABLED_CHANNELS,
    CONF_ENABLED_PULSE,
    CONF_ENABLED_TEMPS,
    CONF_HALVED,
    CONF_MAIN_CHANNEL,
    CONF_MERGED,
    CONF_PULSE,
    CONF_PULSE_DEVICE_CLASS,
    CONF_PULSE_NAME,
    CONF_PULSE_PER_PULSE,
    CONF_PULSE_TIME_UNIT,
    CONF_PULSE_UNIT,
    CONF_RUNNING_WATTS,
    CONF_TEMP_NAMES,
    CONF_VOLTAGE_MAX,
    CONF_VOLTAGE_MIN,
    DEFAULT_RUNNING_WATTS,
    DEFAULT_VOLTAGE_MAX,
    DEFAULT_VOLTAGE_MIN,
)
from .monitor import GemMonitor

PULSE_DEVICE_CLASSES: dict[str, SensorDeviceClass] = {
    "water": SensorDeviceClass.WATER,
    "gas": SensorDeviceClass.GAS,
}


def enabled_channels(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Channel numbers (1-based) to expose.

    Until the user picks channels explicitly, expose the ones that have shown real
    power. Unused CT inputs report junk counters but never any power, so this
    avoids dozens of dead entities (also for each GEM relayed through a DashBox).
    Channels beyond the channel count reported by the GEM are never exposed.
    """
    configured = options.get(CONF_ENABLED_CHANNELS)
    if configured is not None:
        return sorted(int(n) for n in configured if 1 <= int(n) <= len(monitor.channels))
    limit = monitor.num_channels
    return [c.number for c in monitor.channels if c.number <= limit and c.seen_active]


@dataclass(frozen=True)
class MergedSpec:
    """Two channels combined into one 240 V circuit."""

    numbers: tuple[int, int]
    name: str


_MERGED_RE = re.compile(r"^\s*(\d+)\s*\+\s*(\d+)\s*(?:=\s*(.*?))?\s*$")


def parse_merged(text: str) -> list[dict[str, Any]]:
    """Parse "1+2=Dryer, 3+4" into option dicts; raises ValueError when invalid."""
    result: list[dict[str, Any]] = []
    used: set[int] = set()
    for part in re.split(r"[,;\n]", text):
        if not part.strip():
            continue
        match = _MERGED_RE.match(part)
        if match is None:
            raise ValueError("invalid_merged")
        first, second = int(match.group(1)), int(match.group(2))
        if first == second or not (1 <= first <= 48 and 1 <= second <= 48):
            raise ValueError("invalid_merged")
        if first in used or second in used:
            raise ValueError("merged_overlap")
        used.update((first, second))
        result.append({"channels": [first, second], "name": (match.group(3) or "").strip()})
    return result


def format_merged(options: dict[str, Any]) -> str:
    """Inverse of parse_merged for pre-filling the form."""
    parts = []
    for item in options.get(CONF_MERGED, []):
        first, second = item["channels"]
        name = item.get("name") or ""
        parts.append(f"{first}+{second}" + (f"={name}" if name else ""))
    return ", ".join(parts)


def parse_halved(text: str) -> list[int]:
    """Parse "3, 5" into channel numbers; raises ValueError when invalid."""
    result: list[int] = []
    for part in re.split(r"[,;\n]", text):
        part = part.strip()
        if not part:
            continue
        if not part.isdigit():
            raise ValueError("invalid_halved")
        number = int(part)
        if not 1 <= number <= 48 or number in result:
            raise ValueError("invalid_halved")
        result.append(number)
    return sorted(result)


def format_halved(options: dict[str, Any]) -> str:
    """Inverse of parse_halved for pre-filling the form."""
    return ", ".join(str(n) for n in options.get(CONF_HALVED, []))


def halved_channels(options: dict[str, Any]) -> set[int]:
    """Channels whose reported current covers both 240 V legs and must be halved."""
    result: set[int] = set()
    for number in options.get(CONF_HALVED, []):
        try:
            result.add(int(number))
        except (TypeError, ValueError):
            continue
    return result


def merged_specs(monitor: GemMonitor, options: dict[str, Any]) -> list[MergedSpec]:
    """Merged pairs that exist on this monitor (invalid or overlapping ones are skipped)."""
    specs: list[MergedSpec] = []
    used: set[int] = set()
    for item in options.get(CONF_MERGED, []):
        try:
            first, second = (int(n) for n in item["channels"])
        except (KeyError, TypeError, ValueError):
            continue
        numbers = {first, second}
        if len(numbers) != 2 or numbers & used:
            continue
        if any(not 1 <= n <= len(monitor.channels) for n in numbers):
            continue
        used |= numbers
        specs.append(MergedSpec((first, second), item.get("name") or f"Channels {first}+{second}"))
    return specs


def single_channels(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Enabled channels that are not part of a merged pair."""
    merged = {n for spec in merged_specs(monitor, options) for n in spec.numbers}
    return [n for n in enabled_channels(monitor, options) if n not in merged]


def exposed_channels(monitor: GemMonitor, options: dict[str, Any]) -> list[int]:
    """Every physical channel that is exposed, alone or as part of a merged pair."""
    merged = {n for spec in merged_specs(monitor, options) for n in spec.numbers}
    return sorted(set(enabled_channels(monitor, options)) | merged)


def channel_sources(monitor: GemMonitor, options: dict[str, Any]) -> list[tuple[tuple[int, ...], str]]:
    """Merged pairs and single channels with their names, as entities are built per source."""
    sources: list[tuple[tuple[int, ...], str]] = [
        (spec.numbers, spec.name) for spec in merged_specs(monitor, options)
    ]
    sources += [
        ((number,), channel_name(number, options)) for number in single_channels(monitor, options)
    ]
    return sources


def main_channel(monitor: GemMonitor, options: dict[str, Any]) -> int | None:
    """The whole-house channel, if configured and present."""
    value = options.get(CONF_MAIN_CHANNEL)
    if value in (None, "", "none"):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 1 <= number <= len(monitor.channels) else None


def metered_sources(monitor: GemMonitor, options: dict[str, Any]) -> list[tuple[int, ...]]:
    """Everything except the main channel that adds up to the whole-house reading."""
    main = main_channel(monitor, options)
    sources: list[tuple[int, ...]] = [spec.numbers for spec in merged_specs(monitor, options)]
    sources += [(n,) for n in single_channels(monitor, options)]
    return [s for s in sources if main not in s]


def channel_name(number: int, options: dict[str, Any]) -> str:
    """Display name of a channel."""
    return options.get(CONF_CHANNEL_NAMES, {}).get(str(number)) or f"Channel {number}"


_LIMIT_RE = re.compile(r"^\s*(\d+)\s*=\s*(\d+(?:\.\d+)?)\s*$")


def parse_limits(text: str) -> dict[str, float]:
    """Parse "3=20, 5=32.5" into {"3": 20.0, "5": 32.5}; raises ValueError when invalid."""
    result: dict[str, float] = {}
    for part in re.split(r"[,;\n]", text):
        if not part.strip():
            continue
        match = _LIMIT_RE.match(part)
        if match is None:
            raise ValueError("invalid_limits")
        number, value = int(match.group(1)), float(match.group(2))
        if not 1 <= number <= 48 or value <= 0:
            raise ValueError("invalid_limits")
        result[str(number)] = value
    return result


def format_limits(limits: dict[str, float] | None) -> str:
    """Inverse of parse_limits for pre-filling the form."""
    return ", ".join(
        f"{number}={value:g}"
        for number, value in sorted((limits or {}).items(), key=lambda item: int(item[0]))
    )


def channel_limits(options: dict[str, Any], key: str) -> dict[int, float]:
    """Stored per-channel limits (amps or watts) as {channel number: limit}."""
    result: dict[int, float] = {}
    for number, value in (options.get(key) or {}).items():
        try:
            result[int(number)] = float(value)
        except (TypeError, ValueError):
            continue
    return result


def running_watts(options: dict[str, Any]) -> float:
    """Power above which a circuit counts as running."""
    try:
        value = float(options.get(CONF_RUNNING_WATTS, DEFAULT_RUNNING_WATTS))
    except (TypeError, ValueError):
        return DEFAULT_RUNNING_WATTS
    return value if value > 0 else DEFAULT_RUNNING_WATTS


def voltage_range(options: dict[str, Any]) -> tuple[float, float]:
    """Acceptable line voltage (low, high)."""
    try:
        low = float(options.get(CONF_VOLTAGE_MIN, DEFAULT_VOLTAGE_MIN))
        high = float(options.get(CONF_VOLTAGE_MAX, DEFAULT_VOLTAGE_MAX))
    except (TypeError, ValueError):
        return DEFAULT_VOLTAGE_MIN, DEFAULT_VOLTAGE_MAX
    return (low, high) if 0 < low < high else (DEFAULT_VOLTAGE_MIN, DEFAULT_VOLTAGE_MAX)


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
