"""Binary sensors: connection, availability, voltage quality and per-channel alerts."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import CONF_MAX_AMPS, CONF_MAX_WATTS
from .entity import GemEntity, GemHubEntity
from .hub import GemConfigEntry, GemHub
from .monitor import ChannelData, GemMonitor, MergedChannel
from .sensor import extra_enabled
from .settings import channel_limits, channel_sources, running_watts, voltage_range

Source = ChannelData | MergedChannel


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the connection sensor and the per-GEM binary sensors."""
    hub = entry.runtime_data
    async_add_entities([GemConnectionSensor(hub)])

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        async_add_entities([GemOnlineSensor(hub, monitor), GemVoltageProblemSensor(hub, monitor)])
        added: set[tuple[str, tuple[int, ...]]] = set()

        @callback
        def check() -> None:
            """Create the alert sensors of channels that are exposed (and now have data)."""
            options = hub.monitor_options(monitor.serial)
            max_amps = channel_limits(options, CONF_MAX_AMPS)
            max_watts = channel_limits(options, CONF_MAX_WATTS)
            new: list[GemEntity] = []
            for numbers, name in channel_sources(monitor, options):
                if monitor.source(numbers) is None:
                    continue
                wanted: list[tuple[str, type[_ChannelBinary]]] = [("running", GemRunningSensor)]
                if numbers[0] in max_amps:
                    wanted.append(("over_current", GemOverCurrentSensor))
                if numbers[0] in max_watts:
                    wanted.append(("over_power", GemOverPowerSensor))
                for kind, cls in wanted:
                    if (kind, numbers) not in added:
                        added.add((kind, numbers))
                        new.append(cls(hub, monitor, numbers, name))
            if new:
                async_add_entities(new)

        check()
        entry.async_on_unload(
            async_dispatcher_connect(hass, hub.signal_update(monitor.serial), check)
        )

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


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


class GemOnlineSensor(GemEntity, BinarySensorEntity):
    """On while the GEM keeps sending packets (off once its data is stale)."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Online"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "online")

    @property
    def available(self) -> bool:
        return True

    @property
    def is_on(self) -> bool:
        return self.monitor.available


class GemVoltageProblemSensor(GemEntity, BinarySensorEntity):
    """On while the line voltage is outside the configured range."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Voltage out of range"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "voltage_problem")

    @property
    def available(self) -> bool:
        return super().available and self.monitor.voltage is not None

    @property
    def is_on(self) -> bool | None:
        voltage = self.monitor.voltage
        if voltage is None:
            return None
        low, high = voltage_range(self.hub.monitor_options(self.monitor.serial))
        return not low <= voltage <= high

    @property
    def extra_state_attributes(self) -> dict[str, float]:
        low, high = voltage_range(self.hub.monitor_options(self.monitor.serial))
        return {"minimum": low, "maximum": high}


class _ChannelBinary(GemEntity, BinarySensorEntity):
    """Base for the binary sensors of one channel or merged pair."""

    def __init__(
        self,
        hub: GemHub,
        monitor: GemMonitor,
        numbers: tuple[int, ...],
        name: str,
        key: str,
        suffix: str,
    ) -> None:
        prefix = f"ch{numbers[0]}" if len(numbers) == 1 else f"m{numbers[0]}_{numbers[1]}"
        super().__init__(hub, monitor, f"{prefix}_{key}")
        self.numbers = numbers
        self._attr_name = f"{name} {suffix}"

    @property
    def source(self) -> Source | None:
        return self.monitor.source(self.numbers)

    @property
    def options(self) -> dict:
        return self.hub.monitor_options(self.monitor.serial)

    @property
    def available(self) -> bool:
        return super().available and self.source is not None


class GemRunningSensor(_ChannelBinary):
    """On while the circuit draws more than the configured power."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "running", "running")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def is_on(self) -> bool | None:
        source = self.source
        if source is None or source.watts is None:
            return None
        return abs(source.watts) > running_watts(self.options)


class GemOverCurrentSensor(_ChannelBinary):
    """On while the current is above the limit configured for the channel."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "over_current", "over current")

    @property
    def is_on(self) -> bool | None:
        source = self.source
        limit = channel_limits(self.options, CONF_MAX_AMPS).get(self.numbers[0])
        if source is None or source.amps is None or limit is None:
            return None
        return source.amps > limit


class GemOverPowerSensor(_ChannelBinary):
    """On while the power is above the limit configured for the channel."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "over_power", "over power")

    @property
    def is_on(self) -> bool | None:
        source = self.source
        limit = channel_limits(self.options, CONF_MAX_WATTS).get(self.numbers[0])
        if source is None or source.watts is None or limit is None:
            return None
        return abs(source.watts) > limit
