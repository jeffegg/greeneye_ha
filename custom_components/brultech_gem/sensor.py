"""Sensors for GEM monitors."""

from __future__ import annotations

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfApparentPower,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import (
    CONF_EXTRA_SENSORS,
    CONF_PULSE_NAME,
    CONF_PULSE_PER_PULSE,
    CONF_PULSE_TIME_UNIT,
    CONF_PULSE_UNIT,
    CONF_TEMPERATURE_UNIT,
    TIME_UNIT_SECONDS,
)
from .entity import GemEntity
from .hub import GemConfigEntry, GemHub
from .monitor import _WS_PER_KWH, ChannelData, GemMonitor, MergedChannel
from .settings import (
    channel_name,
    enabled_pulses,
    enabled_temps,
    main_channel,
    merged_specs,
    metered_sources,
    pulse_device_class,
    pulse_options,
    single_channels,
    temp_name,
)

Source = ChannelData | MergedChannel


def extra_enabled(hub: GemHub) -> bool:
    """True when the optional sensors should be enabled when they are created."""
    return bool(hub.entry.options.get(CONF_EXTRA_SENSORS))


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
        entities: list[SensorEntity] = [
            GemVoltageSensor(hub, monitor),
            GemLastPacketSensor(hub, monitor),
            GemPacketsSensor(hub, monitor),
            GemPacketIntervalSensor(hub, monitor),
            GemRejectedSensor(hub, monitor),
        ]

        factory = _ChannelEntityFactory(hub, monitor, async_add_entities)
        entities += factory.build()
        # Channels that only show activity later on are added as they appear.
        entry.async_on_unload(
            async_dispatcher_connect(hass, hub.signal_update(monitor.serial), factory.check)
        )

        if main_channel(monitor, options) is not None:
            entities.append(GemUnmeteredPowerSensor(hub, monitor))
            entities.append(GemUnmeteredEnergySensor(hub, monitor))

        for number in enabled_pulses(monitor, options):
            conf = pulse_options(number, options)
            entities.append(GemPulseCountSensor(hub, monitor, number, conf))
            entities.append(GemPulseRateSensor(hub, monitor, number, conf))
        unit = hub.entry.options.get(CONF_TEMPERATURE_UNIT) or monitor.temperature_unit or "C"
        for number in enabled_temps(monitor, options):
            entities.append(
                GemTemperatureSensor(hub, monitor, number, temp_name(number, options), unit)
            )
        async_add_entities(entities)

    for monitor in list(hub.monitors.values()):
        add_monitor(monitor)
    entry.async_on_unload(async_dispatcher_connect(hass, hub.signal_new_monitor, add_monitor))


class _ChannelEntityFactory:
    """Creates the sensors of each channel / merged pair once it qualifies."""

    def __init__(
        self, hub: GemHub, monitor: GemMonitor, add_entities: AddConfigEntryEntitiesCallback
    ) -> None:
        self._hub = hub
        self._monitor = monitor
        self._add = add_entities
        self._added: set[tuple[int, ...]] = set()

    def build(self) -> list[SensorEntity]:
        """Entities for channels that are wanted and not created yet."""
        options = self._hub.monitor_options(self._monitor.serial)
        wanted: list[tuple[tuple[int, ...], str]] = [
            (spec.numbers, spec.name) for spec in merged_specs(self._monitor, options)
        ]
        wanted += [
            ((number,), channel_name(number, options))
            for number in single_channels(self._monitor, options)
        ]
        entities: list[SensorEntity] = []
        for numbers, name in wanted:
            if numbers in self._added:
                continue
            source = self._monitor.source(numbers)
            if source is None:
                continue
            self._added.add(numbers)
            entities += self._entities_for(numbers, name, source)
        return entities

    @callback
    def check(self) -> None:
        """Add entities for channels that became active since the last packet."""
        if entities := self.build():
            self._add(entities)

    def _entities_for(
        self, numbers: tuple[int, ...], name: str, source: Source
    ) -> list[SensorEntity]:
        hub, monitor = self._hub, self._monitor
        entities: list[SensorEntity] = [
            GemPowerSensor(hub, monitor, numbers, name),
            GemEnergySensor(hub, monitor, numbers, name),
            GemEnergyConsumedSensor(hub, monitor, numbers, name),
        ]
        if source.net_metering:
            entities.append(GemEnergyProducedSensor(hub, monitor, numbers, name))
        has_current = source.amps is not None
        if has_current:
            entities += [
                GemCurrentSensor(hub, monitor, numbers, name),
                GemApparentPowerSensor(hub, monitor, numbers, name),
                GemPowerFactorSensor(hub, monitor, numbers, name),
            ]
        if len(numbers) == 2:  # one sensor set per leg of a 240 V circuit
            if has_current:
                entities.append(GemImbalanceSensor(hub, monitor, numbers, name))
            for leg in (1, 2):
                entities.append(GemPowerSensor(hub, monitor, numbers, name, leg=leg))
                if has_current:
                    entities.append(GemCurrentSensor(hub, monitor, numbers, name, leg=leg))
        return entities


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


class _SourceSensor(GemEntity, SensorEntity):
    """Base for sensors of one channel, one merged pair, or one leg of a pair."""

    def __init__(
        self,
        hub: GemHub,
        monitor: GemMonitor,
        numbers: tuple[int, ...],
        name: str,
        key: str,
        suffix: str,
        *,
        leg: int | None = None,
    ) -> None:
        prefix = f"ch{numbers[0]}" if len(numbers) == 1 else f"m{numbers[0]}_{numbers[1]}"
        label = name
        if leg is not None:
            prefix += f"_leg{leg}"
            label = f"{name} leg {leg}"
            numbers = (numbers[leg - 1],)
        super().__init__(hub, monitor, f"{prefix}_{key}")
        self.numbers = numbers
        self._attr_name = f"{label} {suffix}"

    @property
    def source(self) -> Source | None:
        return self.monitor.source(self.numbers)

    @property
    def available(self) -> bool:
        return super().available and self.source is not None


class GemPowerSensor(_SourceSensor):
    """Instantaneous power, derived from energy deltas."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    def __init__(self, hub, monitor, numbers, name, *, leg=None) -> None:
        super().__init__(hub, monitor, numbers, name, "power", "power", leg=leg)
        if leg is not None:
            self._attr_entity_registry_enabled_default = False

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.watts if source else None


class GemEnergySensor(_SourceSensor):
    """Net energy (consumed minus produced)."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "energy", "energy")

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.kwh if source else None


class GemEnergyConsumedSensor(_SourceSensor):
    """Energy consumed; monotonically increasing, for the Energy dashboard."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "energy_consumed", "energy consumed")

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.consumed_kwh if source else None


class GemEnergyProducedSensor(_SourceSensor):
    """Energy fed back (net metering channels)."""

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "energy_produced", "energy produced")

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.produced_kwh if source else None


class GemCurrentSensor(_SourceSensor):
    """Current of a channel; for a merged 240 V pair the average of both legs."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 2

    def __init__(self, hub, monitor, numbers, name, *, leg=None) -> None:
        super().__init__(hub, monitor, numbers, name, "current", "current", leg=leg)

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.amps if source else None


class GemApparentPowerSensor(_SourceSensor):
    """Apparent power (line voltage times current)."""

    _attr_device_class = SensorDeviceClass.APPARENT_POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfApparentPower.VOLT_AMPERE
    _attr_suggested_display_precision = 0
    _attr_entity_registry_enabled_default = False

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "apparent_power", "apparent power")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def native_value(self) -> float | None:
        source = self.source
        return source.apparent_va if source else None


class GemPowerFactorSensor(_SourceSensor):
    """Power factor in percent."""

    _attr_device_class = SensorDeviceClass.POWER_FACTOR
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_suggested_display_precision = 0
    _attr_entity_registry_enabled_default = False

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "power_factor", "power factor")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def native_value(self) -> float | None:
        source = self.source
        factor = source.power_factor if source else None
        return None if factor is None else factor * 100


class GemImbalanceSensor(_SourceSensor):
    """Difference between the currents of the two legs of a merged 240 V circuit."""

    _attr_device_class = SensorDeviceClass.CURRENT
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_suggested_display_precision = 2
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, hub, monitor, numbers, name) -> None:
        super().__init__(hub, monitor, numbers, name, "imbalance", "leg imbalance")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def native_value(self) -> float | None:
        source = self.source
        if not isinstance(source, MergedChannel):
            return None
        first, second = (leg.amps for leg in source.legs)
        if first is None or second is None:
            return None
        return abs(first - second)


class GemLastPacketSensor(GemEntity, SensorEntity):
    """When the last packet arrived (stays available while the GEM is silent)."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Last packet"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "last_packet")

    @property
    def available(self) -> bool:
        return self.monitor.last_seen is not None

    @property
    def native_value(self):
        return self.monitor.last_seen


class GemPacketsSensor(GemEntity, SensorEntity):
    """Number of packets received since Home Assistant started."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_name = "Packets received"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "packets")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def native_value(self) -> int:
        return self.monitor.packets


class GemPacketIntervalSensor(GemEntity, SensorEntity):
    """Measured time between packets."""

    _attr_device_class = SensorDeviceClass.DURATION
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 1
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_name = "Measured packet interval"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "measured_interval")
        self._attr_entity_registry_enabled_default = extra_enabled(hub)

    @property
    def native_value(self) -> float | None:
        return self.monitor.packet_interval


class GemRejectedSensor(GemEntity, SensorEntity):
    """Counter readings held back because they were implausible."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_name = "Rejected readings"

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "rejected_readings")

    @property
    def native_value(self) -> int:
        return self.monitor.rejected_samples


class _UnmeteredBase(GemEntity):
    """Whole-house channel minus everything else that is metered."""

    def _parts(self) -> tuple[Source, list[Source]] | None:
        options = self.hub.monitor_options(self.monitor.serial)
        main_number = main_channel(self.monitor, options)
        if main_number is None:
            return None
        main = self.monitor.source((main_number,))
        others = [self.monitor.source(n) for n in metered_sources(self.monitor, options)]
        if main is None or any(part is None for part in others):
            return None
        return main, [part for part in others if part is not None]


class GemUnmeteredPowerSensor(_UnmeteredBase, SensorEntity):
    """Power not covered by any other metered circuit."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 0

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "unmetered_power")
        self._attr_name = "Unmetered power"

    @property
    def native_value(self) -> float | None:
        parts = self._parts()
        if parts is None or parts[0].watts is None:
            return None
        main, others = parts
        if any(part.watts is None for part in others):
            return None
        assert main.watts is not None
        return main.watts - sum(part.watts or 0 for part in others)


class GemUnmeteredEnergySensor(_UnmeteredBase, RestoreSensor):
    """Energy not covered by any other metered circuit.

    Built from the energy added by each packet, because the absolute counters of
    different channels do not start from the same value.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_suggested_display_precision = 3

    def __init__(self, hub: GemHub, monitor: GemMonitor) -> None:
        super().__init__(hub, monitor, "unmetered_energy")
        self._attr_name = "Unmetered energy"
        self._total_ws = 0.0
        self._last_packets = monitor.packets

    async def async_added_to_hass(self) -> None:
        """Restore the accumulated total."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_sensor_data()) is not None:
            try:
                self._total_ws = float(last.native_value) * _WS_PER_KWH
            except (TypeError, ValueError):
                pass

    @callback
    def _handle_update(self) -> None:
        if self.monitor.packets != self._last_packets:
            self._last_packets = self.monitor.packets
            parts = self._parts()
            if parts is not None:
                main, others = parts
                deltas = [main.delta_net_ws] + [part.delta_net_ws for part in others]
                if all(delta is not None for delta in deltas):
                    value = (main.delta_net_ws or 0) - sum(d or 0 for d in deltas[1:])
                    self._total_ws += max(value, 0.0)
        self.async_write_ha_state()

    @property
    def native_value(self) -> float:
        return self._total_ws / _WS_PER_KWH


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
