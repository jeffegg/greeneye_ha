"""State model for a single GreenEye Monitor, fed by parsed packets."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from siobrultech_protocols.gem.packets import Packet, PacketFormatType

from .api import GemSettings
from .const import (
    NUM_PULSE_COUNTERS,
    NUM_TEMPERATURE_SENSORS,
    STALE_INTERVAL_FACTOR,
    STALE_MIN_SECONDS,
)

_SECONDS_MOD = 1 << 24  # 3 byte counter
_PULSE_MOD = 1 << 24  # 3 byte counter
_WATT_SECONDS_MOD = 1 << 40  # 5 byte counter
_WS_PER_KWH = 1000 * 3600
_MIN_TEMPERATURE = -100.0  # below this a reading is a missing probe in either unit
# Unused inputs read uninitialised memory; a real circuit never draws this much.
_MAX_PLAUSIBLE_WATTS = 1_000_000
_MIN_APPARENT_VA = 1.0


def _delta(cur: int, prev: int, modulus: int) -> int:
    """Return how much a rolling counter advanced.

    Handles legitimate roll-over (previous value near the top of the range). If
    the counter went backwards by any other means it was reset on the device
    (e.g. ^^^SYSRSTA), in which case everything since the reset is `cur`.
    """
    if cur >= prev:
        return cur - prev
    if prev >= modulus * 0.9:
        return modulus - prev + cur
    return cur


@dataclass(slots=True)
class ChannelData:
    """One CT channel."""

    number: int  # 1-based
    absolute_ws: int | None = None
    polarized_ws: int | None = None
    amps: float | None = None
    watts: float | None = None
    net_metering: bool | None = None
    ct_type: int | None = None
    ct_range: int | None = None
    voltage: float | None = None
    # Net energy (consumed minus produced) added by the last packet, in watt-seconds.
    delta_net_ws: float | None = None
    # True once real power was measured: unused inputs only ever show junk.
    seen_active: bool = False

    @property
    def _produced_ws(self) -> int:
        # Polarized counters are only meaningful on net-metering channels.
        return (self.polarized_ws or 0) if self.net_metering else 0

    @property
    def consumed_kwh(self) -> float | None:
        """Energy taken from the grid / load side, only ever increasing."""
        if self.absolute_ws is None:
            return None
        return (self.absolute_ws - self._produced_ws) / _WS_PER_KWH

    @property
    def produced_kwh(self) -> float | None:
        """Energy fed back (net metering channels only)."""
        if self.absolute_ws is None:
            return None
        return self._produced_ws / _WS_PER_KWH

    @property
    def kwh(self) -> float | None:
        """Net energy: consumed minus produced."""
        if self.absolute_ws is None:
            return None
        produced = self._produced_ws
        return (self.absolute_ws - 2 * produced) / _WS_PER_KWH

    @property
    def apparent_va(self) -> float | None:
        """Apparent power from the measured current and line voltage."""
        if self.amps is None or self.voltage is None:
            return None
        return self.amps * self.voltage

    @property
    def power_factor(self) -> float | None:
        """Real power divided by apparent power (0..1)."""
        return _power_factor(self.watts, self.apparent_va)

    @property
    def has_activity(self) -> bool:
        """True if the channel ever recorded anything."""
        return bool(self.absolute_ws) or bool(self.amps)


def _power_factor(watts: float | None, apparent: float | None) -> float | None:
    if watts is None or apparent is None or apparent < _MIN_APPARENT_VA:
        return None
    return min(abs(watts) / apparent, 1.0)


def _sum(values: list[float | None]) -> float | None:
    if any(v is None for v in values):
        return None
    return float(sum(v for v in values if v is not None))


class MergedChannel:
    """Two CT channels measuring the two legs of one 240 V circuit.

    Each leg is metered against the single measured line voltage, so power and
    energy of the circuit are the sums. The load current flows through both
    legs, so the circuit current is the average (not the sum) of the legs.
    """

    def __init__(self, legs: tuple[ChannelData, ChannelData]) -> None:
        self.legs = legs

    @property
    def number(self) -> int:
        return self.legs[0].number

    @property
    def watts(self) -> float | None:
        return _sum([leg.watts for leg in self.legs])

    @property
    def kwh(self) -> float | None:
        return _sum([leg.kwh for leg in self.legs])

    @property
    def consumed_kwh(self) -> float | None:
        return _sum([leg.consumed_kwh for leg in self.legs])

    @property
    def produced_kwh(self) -> float | None:
        return _sum([leg.produced_kwh for leg in self.legs])

    @property
    def amps(self) -> float | None:
        total = _sum([leg.amps for leg in self.legs])
        return None if total is None else total / len(self.legs)

    @property
    def apparent_va(self) -> float | None:
        return _sum([leg.apparent_va for leg in self.legs])

    @property
    def power_factor(self) -> float | None:
        return _power_factor(self.watts, self.apparent_va)

    @property
    def net_metering(self) -> bool | None:
        flags = [leg.net_metering for leg in self.legs]
        if any(flags):
            return True
        return None if any(flag is None for flag in flags) else False

    @property
    def delta_net_ws(self) -> float | None:
        return _sum([leg.delta_net_ws for leg in self.legs])

    @property
    def seen_active(self) -> bool:
        return any(leg.seen_active for leg in self.legs)


@dataclass(slots=True)
class PulseData:
    """One pulse counter."""

    number: int  # 1-based
    pulses: int | None = None
    pulses_per_second: float | None = None


@dataclass(slots=True)
class TemperatureData:
    """One temperature sensor."""

    number: int  # 1-based
    value: float | None = None


@dataclass
class GemMonitor:
    """Everything known about one GEM, however it reaches us."""

    serial: int
    packet_format: PacketFormatType | None = None
    has_polarized: bool = False
    voltage: float | None = None
    seconds: int | None = None
    packet_interval: float | None = None
    last_seen: datetime | None = None
    settings: GemSettings | None = None
    channels: list[ChannelData] = field(default_factory=list)
    pulses: list[PulseData] = field(
        default_factory=lambda: [PulseData(n + 1) for n in range(NUM_PULSE_COUNTERS)]
    )
    temperatures: list[TemperatureData] = field(
        default_factory=lambda: [TemperatureData(n + 1) for n in range(NUM_TEMPERATURE_SENSORS)]
    )
    available: bool = False
    packets: int = 0  # number of packets processed so far
    last_packet: Packet | None = None

    def source(self, numbers: tuple[int, ...]) -> ChannelData | MergedChannel | None:
        """A single channel, or two channels merged into one 240 V circuit."""
        if any(not 1 <= n <= len(self.channels) for n in numbers):
            return None
        legs = tuple(self.channels[n - 1] for n in numbers)
        if len(legs) == 1:
            return legs[0]
        if len(legs) == 2:
            return MergedChannel((legs[0], legs[1]))
        return None

    @property
    def num_channels(self) -> int:
        """Number of channels physically present (when known) or in the packet."""
        if self.settings is not None and self.channels:
            return min(self.settings.num_channels, len(self.channels))
        return len(self.channels)

    @property
    def temperature_unit(self) -> str | None:
        """Unit reported by the device, if known."""
        return self.settings.temperature_unit if self.settings else None

    @property
    def stale_after(self) -> float:
        """Seconds without a packet after which the data is considered stale."""
        interval = self.packet_interval
        if self.settings and self.settings.packet_send_interval:
            interval = float(self.settings.packet_send_interval)
        return max(STALE_MIN_SECONDS, STALE_INTERVAL_FACTOR * (interval or 0))

    def apply_settings(self, settings: GemSettings) -> None:
        """Merge settings read from the device."""
        self.settings = settings
        for channel in self.channels:
            idx = channel.number - 1
            if idx < len(settings.channel_net_metering):
                channel.net_metering = settings.channel_net_metering[idx]
            if idx < len(settings.ct_types):
                channel.ct_type = settings.ct_types[idx]
            if idx < len(settings.ct_ranges):
                channel.ct_range = settings.ct_ranges[idx]

    def update_from_packet(self, packet: Packet, now: datetime | None = None) -> None:
        """Merge a freshly parsed packet and derive power / rates."""
        now = now or datetime.now(UTC)
        self.packet_format = packet.packet_format.type
        self.has_polarized = packet.polarized_watt_seconds is not None

        if len(self.channels) != len(packet.absolute_watt_seconds):
            old = {c.number: c for c in self.channels}
            self.channels = [
                old.get(n + 1) or ChannelData(n + 1)
                for n in range(len(packet.absolute_watt_seconds))
            ]
            if self.settings:
                self.apply_settings(self.settings)

        elapsed: int | None = None
        if self.seconds is not None:
            if packet.seconds >= self.seconds:
                elapsed = packet.seconds - self.seconds
            elif self.seconds >= _SECONDS_MOD * 0.9:
                elapsed = _SECONDS_MOD - self.seconds + packet.seconds
            # else: the device rebooted, no meaningful elapsed time
        if elapsed:
            self.packet_interval = (
                float(elapsed)
                if self.packet_interval is None
                else 0.7 * self.packet_interval + 0.3 * elapsed
            )

        for idx, channel in enumerate(self.channels):
            new_abs = packet.absolute_watt_seconds[idx]
            new_pol = packet.polarized_watt_seconds[idx] if packet.polarized_watt_seconds else None
            if elapsed and channel.absolute_ws is not None:
                d_abs = _delta(new_abs, channel.absolute_ws, _WATT_SECONDS_MOD)
                d_pol = (
                    _delta(new_pol, channel.polarized_ws, _WATT_SECONDS_MOD)
                    if channel.net_metering
                    and new_pol is not None
                    and channel.polarized_ws is not None
                    else 0
                )
                net = (d_abs - d_pol) - d_pol
                channel.delta_net_ws = float(net)
                channel.watts = net / elapsed
                if 1 <= abs(channel.watts) <= _MAX_PLAUSIBLE_WATTS:
                    channel.seen_active = True
            else:
                channel.delta_net_ws = None
            channel.absolute_ws = new_abs
            channel.polarized_ws = new_pol
            channel.amps = packet.currents[idx] if packet.currents else None
            channel.voltage = packet.voltage

        for idx, pulse in enumerate(self.pulses):
            if idx >= len(packet.pulse_counts):
                break
            new_count = packet.pulse_counts[idx]
            if elapsed and pulse.pulses is not None:
                pulse.pulses_per_second = _delta(new_count, pulse.pulses, _PULSE_MOD) / elapsed
            pulse.pulses = new_count

        for idx, temp in enumerate(self.temperatures):
            if idx < len(packet.temperatures):
                value = packet.temperatures[idx]
                # Unconnected probes report garbage far below any real reading.
                temp.value = value if value is not None and value > _MIN_TEMPERATURE else None

        self.voltage = packet.voltage
        self.seconds = packet.seconds
        self.last_seen = now
        self.last_packet = packet
        self.packets += 1
        self.available = True
