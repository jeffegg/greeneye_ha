"""Sensors for GEM monitors."""

from __future__ import annotations

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_PULSE_NAME,
    CONF_PULSE_PER_PULSE,
    CONF_PULSE_TIME_UNIT,
    CONF_PULSE_UNIT,
    CONF_TEMPERATURE_UNIT,
    TIME_UNIT_SECONDS,
)
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import GemMonitor
from .settings import (
    channel_name,
    enabled_channels,
    enabled_pulses,
    enabled_temps,
    pulse_device_class,
    pulse_options,
    temp_name,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GemConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors for every monitor, now and when new ones are discovered."""
    hub = entry.runtime_data

    @callback
    def add_monitor(monitor: GemMonitor) -> None:
        options = hub.monitor_options(monitor.serial)
        entities: list[SensorEntity] = [GemVoltageSensor(hub, monitor)]
        for number in enabled_channels(monitor, options):
            entities.append(GemPowerSensor(hub, monitor, number, channel_name(number, options)))
            entities.append(GemEnergySensor(hub, monitor, number, channel_name(number, options)))
            if monitor.channels[number - 1].amps is not None:
                entities.append(
                    GemCurrentSensor(hub, monitor, number, channel_name(number, options))
                )
        for number in enabled_pulses(monitor, options):
            conf = pulse_options(number, hub.monitor_options(monitor.serial))
            entities.append(GemPulseCountSensor(hub, monitor, number, conf))
            entities.append(GemPulseRateSensor(hub, monitor, number, conf))
        unit = hub.entry.options.get(CONF_TEMPERATURE_UNIT) or monitor.temperature_unit or "C"
        for number in enabled_temps(monitor, options):
            entities.append(GemTemperatureSensor(hub, monitor, number, temp_name(number, options), unit))
        async_add_entities(entities)

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


class GemVoltageSensor(GemEntity, SensorEntity):
    """Line voltage."""

    _attr_device_class = SensorDeviceClass.VOLTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricPotential.VOLT
    _attr_suggested_display_precision = 1

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "voltage")
        self._attr_name = "Voltage"

    @property
    def native_value(self) -> float | None:
        return self.monitor.voltage


class _ChannelSensor(GemEntity, SensorEntity):
    def __init__(
        self, hub: GemHub, monitor: GemMonitor, number: int, name: str, key: str, suffix: str
    ) -> None:
        super().__init__(hub, monitor, f"ch{number}_{key}")
        self.number = number
        self._attr_name = f"{name} {suffix}"

    @property
    def channel(self):
        return self.monitor.channels[self.number - 1]

    @property
    def available(self) -> bool:
        return super().available and self.number <= len(self.monitor.channels)


class GemPowerSensor(_ChannelSensor):
    """Instantaneous power of a channel, derived from energy deltas."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    def __init__(self, hub, monitor, number, name) -> None:
        super().__init__(hub, monitor, number, name, "power", "power")

    @property
    def native_value(self) -> float | None:
        return self.channel.watts


class GemEnergySensor(_ChannelSensor):
    """Net energy of a channel."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3

    def __init__(self, hub, monitor, number, name) -> None:
        super().__init__(hub, monitor, number, name, "energy", "energy")

    @property
    def native_value(self) -> float | None:
        return self.channel.kwh


class GemCurrentSensor(_ChannelSensor):
    """Current of a channel."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 2
    _attr_entity_registry_enabled_default = False

    def __init__(self, hub, monitor, number, name) -> None:
        super().__init__(hub, monitor, number, name, "current", "current")

    @property
    def native_value(self) -> float | None:
        return self.channel.amps


class _PulseSensor(GemEntity, SensorEntity):
    def __init__(
        self, hub: GemHub, monitor: GemMonitor, number: int, conf: dict, key: str, suffix: str
    ) -> None:
        super().__init__(hub, monitor, f"pulse{number}_{key}")
        self.number = number
        self.conf = conf
        self._attr_name = f"{conf[CONF_PULSE_NAME]}{suffix}"

    @property
    def pulse(self):
        return self.monitor.pulses[self.number - 1]


class GemPulseCountSensor(_PulseSensor):
    """Accumulated pulses converted with the configured unit."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING

    def __init__(self, hub, monitor, number, conf) -> None:
        super().__init__(hub, monitor, number, conf, "count", "")
        self._attr_native_unit_of_measurement = conf[CONF_PULSE_UNIT]
        self._attr_device_class = pulse_device_class(conf)

    @property
    def native_value(self) -> float | None:
        if self.pulse.pulses is None:
            return None
        return self.pulse.pulses * self.conf[CONF_PULSE_PER_PULSE]


class GemPulseRateSensor(_PulseSensor):
    """Pulse rate in <unit>/<time unit>."""

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, hub, monitor, number, conf) -> None:
        super().__init__(hub, monitor, number, conf, "rate", " rate")
        self._attr_native_unit_of_measurement = (
            f"{conf[CONF_PULSE_UNIT]}/{conf[CONF_PULSE_TIME_UNIT]}"
        )

    @property
    def native_value(self) -> float | None:
        rate = self.pulse.pulses_per_second
        if rate is None:
            return None
        return (
            rate
            * self.conf[CONF_PULSE_PER_PULSE]
            * TIME_UNIT_SECONDS[self.conf[CONF_PULSE_TIME_UNIT]]
        )


class GemTemperatureSensor(GemEntity, SensorEntity):
    """One-wire temperature probe."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 1

    def __init__(self, hub, monitor, number, name, unit) -> None:
        super().__init__(hub, monitor, f"temp{number}")
        self.number = number
        self._attr_name = name
        self._attr_native_unit_of_measurement = (
            UnitOfTemperature.FAHRENHEIT if unit == "F" else UnitOfTemperature.CELSIUS
        )

    @property
    def native_value(self) -> float | None:
        return self.monitor.temperatures[self.number - 1].value
