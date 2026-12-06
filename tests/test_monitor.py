from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from siobrultech_protocols.gem.packets import PacketFormatType

from custom_components.brultech_gem.api import parse_all_settings
from custom_components.brultech_gem.monitor import GemMonitor, _delta

from .helpers import make_packet, settings_response

T0 = datetime(2026, 1, 1, tzinfo=UTC)


def test_delta_rollover_and_reset() -> None:
    mod = 1 << 24
    assert _delta(150, 100, mod) == 50
    assert _delta(5, mod - 10, mod) == 15  # rolled over
    assert _delta(5, 5000, mod) == 5  # device was reset


def test_power_energy_and_pulses() -> None:
    mon = GemMonitor(1004567)
    mon.update_from_packet(make_packet(seconds=1000, absolute={1: 3_600_000}, pulses=[10, 0, 0, 0]), T0)
    assert mon.available
    assert mon.channels[0].watts is None  # needs two packets
    assert mon.channels[0].kwh == 1.0

    # 600 s later: 1800000 Ws = 3000 W average; 60 pulses = 0.1 pulse/s
    mon.update_from_packet(
        make_packet(seconds=1600, absolute={1: 3_600_000 + 1_800_000}, pulses=[70, 0, 0, 0]),
        T0 + timedelta(seconds=600),
    )
    assert mon.channels[0].watts == 3000
    assert mon.pulses[0].pulses_per_second == 0.1
    assert mon.packet_interval == 600


def test_net_metering_production() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={2: 0}, polarized={2: 0}), T0)
    mon.channels[1].net_metering = True
    # produced 1000 Ws and consumed 0 in 10 s: absolute counts both directions
    mon.update_from_packet(
        make_packet(seconds=10, absolute={2: 1000}, polarized={2: 1000}), T0 + timedelta(seconds=10)
    )
    assert mon.channels[1].watts == -100
    assert mon.channels[1].kwh == -1000 / 3_600_000


def test_polarized_ignored_without_net_metering() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={2: 0}, polarized={2: 123}), T0)
    mon.update_from_packet(
        make_packet(seconds=10, absolute={2: 1000}, polarized={2: 9_999_999}), T0 + timedelta(seconds=10)
    )
    assert mon.channels[1].watts == 100
    assert mon.channels[1].kwh == 1000 / 3_600_000


def test_missing_temperature_probes_are_ignored() -> None:
    mon = GemMonitor(1)
    pkt = make_packet(seconds=0, absolute={1: 1})
    pkt.temperatures = [59.9, -29235.1, None, -28536.7, 70.0, 0.0, 0.0, 0.0]
    mon.update_from_packet(pkt, T0)
    assert [t.value for t in mon.temperatures[:5]] == [59.9, None, None, None, 70.0]


def test_counter_reset_does_not_spike() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=100, absolute={1: 9_000_000}), T0)
    mon.update_from_packet(make_packet(seconds=110, absolute={1: 100}), T0 + timedelta(seconds=10))
    assert mon.channels[0].watts == 10  # 100 Ws / 10 s


def test_active_channels_only_exposed_by_default() -> None:
    from custom_components.brultech_gem.settings import enabled_channels

    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={1: 5, 3: 7, 4: 9}), T0)
    assert enabled_channels(mon, {}) == []  # nothing measured yet
    # channel 4 only shows a counter that does not move: junk, never power
    mon.update_from_packet(
        make_packet(seconds=10, absolute={1: 5005, 3: 7007, 4: 9}), T0 + timedelta(seconds=10)
    )
    assert enabled_channels(mon, {}) == [1, 3]
    assert enabled_channels(mon, {"enabled_channels": ["2"]}) == [2]


def test_implausible_power_does_not_mark_channel_active() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={5: 0}), T0)
    mon.update_from_packet(make_packet(seconds=1, absolute={5: 9_000_000}), T0 + timedelta(seconds=1))
    assert not mon.channels[4].seen_active


def test_consumed_produced_and_net_energy() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={2: 7_200_000}, polarized={2: 1_800_000}), T0)
    channel = mon.channels[1]
    channel.net_metering = True
    assert channel.produced_kwh == 0.5
    assert channel.consumed_kwh == 1.5
    assert channel.kwh == 1.0  # 1.5 consumed - 0.5 produced
    channel.net_metering = False
    assert channel.produced_kwh == 0
    assert channel.consumed_kwh == 2.0


def test_current_apparent_power_and_power_factor() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={1: 0}, currents={1: 10.0}), T0)
    mon.update_from_packet(
        make_packet(seconds=10, absolute={1: 6020}, currents={1: 10.0}), T0 + timedelta(seconds=10)
    )
    channel = mon.channels[0]
    assert channel.amps == 10.0
    assert channel.watts == 602
    assert channel.apparent_va == pytest.approx(1205)
    assert channel.power_factor == pytest.approx(0.4996, abs=1e-3)


def test_halved_channel_reports_circuit_current() -> None:
    """Both 240 V legs on one channel: current halved, voltage doubled, power untouched."""
    mon = GemMonitor(1)
    mon.halved_channels = {1}
    mon.update_from_packet(make_packet(seconds=0, absolute={1: 0}, currents={1: 20.0}), T0)
    mon.update_from_packet(
        make_packet(seconds=10, absolute={1: 24_000}, currents={1: 20.0}),
        T0 + timedelta(seconds=10),
    )
    channel = mon.channels[0]
    assert channel.amps == 10.0  # circuit current, not the summed CT reading
    assert channel.watts == 2400  # power is already correct and stays untouched
    assert channel.apparent_va == pytest.approx(10.0 * 241)  # 240 V times circuit current
    assert channel.power_factor == pytest.approx(2400 / 2410, abs=1e-3)
    # An unflagged channel in the same packet is not affected.
    mon2 = GemMonitor(1)
    mon2.update_from_packet(make_packet(seconds=0, absolute={1: 0}, currents={1: 20.0}), T0)
    assert mon2.channels[0].amps == 20.0


def test_power_factor_needs_current() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={1: 0}), T0)
    mon.update_from_packet(make_packet(seconds=10, absolute={1: 1000}), T0 + timedelta(seconds=10))
    assert mon.channels[0].power_factor is None


def test_merged_240v_circuit() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(
        make_packet(seconds=0, absolute={1: 0, 2: 0}, currents={1: 20.0, 2: 20.0}), T0
    )
    mon.update_from_packet(
        make_packet(seconds=10, absolute={1: 12_000, 2: 12_000}, currents={1: 20.0, 2: 22.0}),
        T0 + timedelta(seconds=10),
    )
    merged = mon.source((1, 2))
    assert merged.watts == 2400  # both legs add up
    assert merged.amps == 21.0  # the same current flows through both legs
    assert merged.kwh == pytest.approx(24_000 / 3_600_000)
    assert merged.consumed_kwh == pytest.approx(24_000 / 3_600_000)
    assert merged.apparent_va == pytest.approx((20 + 22) * 120.5)
    assert merged.power_factor == pytest.approx(2400 / ((20 + 22) * 120.5), abs=1e-3)
    assert merged.seen_active
    assert mon.source((1,)) is mon.channels[0]
    assert mon.source((1, 99)) is None


def test_merged_needs_every_leg() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0, absolute={1: 0, 2: 0}), T0)
    merged = mon.source((1, 2))
    assert merged.watts is None
    assert merged.net_metering is None


def test_packet_counter_and_last_packet() -> None:
    mon = GemMonitor(1)
    packet = make_packet(seconds=0)
    mon.update_from_packet(packet, T0)
    assert mon.packets == 1
    assert mon.last_packet is packet


def test_stale_threshold_uses_interval() -> None:
    mon = GemMonitor(1)
    mon.update_from_packet(make_packet(seconds=0), T0)
    mon.update_from_packet(make_packet(seconds=60), T0 + timedelta(seconds=60))
    assert mon.stale_after == 300  # 5 * 60


def test_settings_parser() -> None:
    parsed = parse_all_settings(settings_response(num_channels=32, send_interval=12, fahrenheit=True))
    assert parsed is not None
    assert parsed.num_channels == 32
    assert parsed.packet_send_interval == 12
    assert parsed.packet_format is PacketFormatType.BIN48_NET_TIME
    assert parsed.temperature_unit == "F"
    assert parsed.ct_types[0] == 2
    assert parsed.ct_ranges[:4] == [3, 3, 3, 3]
    assert all(parsed.channel_net_metering)


def test_settings_parser_incomplete() -> None:
    assert parse_all_settings("ALL\r\n00") is None
