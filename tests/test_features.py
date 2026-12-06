"""Glitch rejection, settings cache, allowed networks, limits and the alert sensors."""

from __future__ import annotations

import pytest

from custom_components.brultech_gem import binary_sensor, sensor
from custom_components.brultech_gem.api import parse_all_settings
from custom_components.brultech_gem.const import (
    CONF_ALLOWED_NETWORKS,
    CONF_EXTRA_SENSORS,
    CONF_MAX_AMPS,
    CONF_MAX_WATTS,
    CONF_MONITORS,
    CONF_RECONNECT_MAX,
    CONF_RECONNECT_MIN,
    CONF_VOLTAGE_MAX,
    CONF_VOLTAGE_MIN,
)
from custom_components.brultech_gem.listener import ListenServer, parse_networks
from custom_components.brultech_gem.monitor import GemMonitor
from custom_components.brultech_gem.settings import format_limits, parse_limits

from .helpers import make_packet, settings_response
from .test_entities import SERIAL, feed, make_hub, setup_platform

JUNK = 2**39  # far more than any circuit can draw in ten seconds


def _monitor() -> GemMonitor:
    monitor = GemMonitor(SERIAL)
    monitor.update_from_packet(make_packet(seconds=0, absolute={1: 0}))
    monitor.update_from_packet(make_packet(seconds=10, absolute={1: 36_000}))
    return monitor


# ------------------------------------------------------------ glitch rejection


def test_implausible_counter_is_held_back() -> None:
    monitor = _monitor()
    monitor.update_from_packet(make_packet(seconds=20, absolute={1: JUNK}))
    channel = monitor.channels[0]
    assert monitor.rejected_samples == 1
    assert channel.absolute_ws == 36_000  # the last good value is kept
    monitor.update_from_packet(make_packet(seconds=30, absolute={1: 72_000}))
    assert channel.watts == pytest.approx(3600.0)
    assert channel.absolute_ws == 72_000


def test_consistent_new_baseline_is_accepted_after_three_packets() -> None:
    monitor = _monitor()
    for step in range(3):
        monitor.update_from_packet(
            make_packet(seconds=20 + 10 * step, absolute={1: JUNK + 36_000 * step})
        )
    channel = monitor.channels[0]
    assert monitor.rejected_samples == 2
    assert channel.absolute_ws == JUNK + 72_000
    assert channel.watts is None  # no rate across a re-baseline


def test_counter_reset_to_small_value_is_not_rejected() -> None:
    monitor = _monitor()
    monitor.update_from_packet(make_packet(seconds=20, absolute={1: 100}))
    assert monitor.rejected_samples == 0
    assert monitor.channels[0].absolute_ws == 100


# ------------------------------------------------------------- settings cache


async def test_cached_settings_are_used_until_the_device_answers() -> None:
    monitor = GemMonitor(SERIAL)
    settings = parse_all_settings(settings_response(num_channels=8))
    monitor.apply_settings(settings)
    snapshot = monitor.settings_snapshot()
    assert snapshot is not None and snapshot["num_channels"] == 8

    fresh = GemMonitor(SERIAL)
    fresh.apply_cached(snapshot)
    fresh.update_from_packet(make_packet(seconds=0, absolute={1: 0}))
    assert fresh.settings is None
    assert fresh.num_channels == 8
    assert fresh.channels[0].net_metering is True


async def test_hub_remembers_settings_between_runs(store) -> None:
    hub = make_hub()
    hub._store = type("S", (), {"async_delay_save": lambda s, f, d=0: store.update({"x": f()})})()
    monitor = GemMonitor(SERIAL)
    monitor.apply_settings(parse_all_settings(settings_response(num_channels=16)))
    hub._cache[str(SERIAL)] = monitor.settings_snapshot()
    hub._store.async_delay_save(lambda: dict(hub._cache), 5)
    assert store["x"][str(SERIAL)]["num_channels"] == 16


# ------------------------------------------------------------- networks / limits


def test_parse_networks() -> None:
    nets = parse_networks("10.230.0.0/24, 10.230.1.5")
    assert [str(n) for n in nets] == ["10.230.0.0/24", "10.230.1.5/32"]
    assert parse_networks("  ") == []
    with pytest.raises(ValueError):
        parse_networks("not-an-address")
    with pytest.raises(ValueError):
        parse_networks("fe80::/64")


def test_listen_server_routes_by_network() -> None:
    server = ListenServer(8000)
    hub_a, hub_b = object(), object()
    server.register(hub_a, {"10.230.0.110"}, parse_networks("10.230.1.0/24"))  # type: ignore[arg-type]
    assert server.route("10.230.0.110") is hub_a
    assert server.route("10.230.1.77") is hub_a
    assert server.route("10.230.2.1") is None
    with pytest.raises(ValueError):
        server.register(hub_b, set(), parse_networks("10.230.1.128/25"))  # type: ignore[arg-type]
    server.unregister(hub_a)  # type: ignore[arg-type]
    assert server.is_empty


def test_parse_and_format_limits() -> None:
    assert parse_limits("3=20, 5=32.5") == {"3": 20.0, "5": 32.5}
    assert parse_limits("") == {}
    assert format_limits({"5": 32.5, "3": 20.0}) == "3=20, 5=32.5"
    for bad in ("3", "3=abc", "0=5", "49=5", "3=0", "3=-1"):
        with pytest.raises(ValueError):
            parse_limits(bad)


def test_reconnect_bounds_and_networks_from_options() -> None:
    hub = make_hub(options={CONF_RECONNECT_MIN: 5, CONF_RECONNECT_MAX: 2})
    assert hub._reconnect_bounds() == (5, 5)
    hub = make_hub(options={CONF_ALLOWED_NETWORKS: "garbage"})
    assert hub._allowed_networks() == []


# --------------------------------------------------------------- entities


def _by_key(entities):
    return {e.unique_id.split("_", 2)[-1]: e for e in entities}


async def test_optional_sensors_follow_the_extra_sensors_option(monkeypatch) -> None:
    hub = make_hub()
    feed(hub)
    off = {e.unique_id: e for e in await setup_platform(sensor, hub, monkeypatch)}
    hub = make_hub(options={CONF_EXTRA_SENSORS: True})
    feed(hub)
    on = {e.unique_id: e for e in await setup_platform(sensor, hub, monkeypatch)}
    packets = next(k for k in off if k.endswith("_packets"))
    assert off[packets].entity_registry_enabled_default is False
    assert on[packets].entity_registry_enabled_default is True


async def test_alert_binary_sensors(monkeypatch) -> None:
    options = {
        CONF_MONITORS: {
            str(SERIAL): {
                CONF_MAX_WATTS: {"1": 3000.0},
                CONF_MAX_AMPS: {"2": 10.0},
                CONF_VOLTAGE_MIN: 125.0,
                CONF_VOLTAGE_MAX: 130.0,
            }
        }
    }
    hub = make_hub(options=options)
    feed(hub)
    entities = await setup_platform(binary_sensor, hub, monkeypatch)
    names = {e.name: e for e in entities}
    assert "Voltage out of range" in names and "Online" in names and "Connection" in names
    assert names["Voltage out of range"].is_on is True  # 120.5 V is below 125 V
    over_power = next(e for e in entities if e.name.endswith("over power"))
    assert over_power.is_on is True  # channel 1 draws 3600 W
    assert any(e.name.endswith("running") for e in entities)
    assert names["Online"].is_on is True
    hub.monitors[SERIAL].available = False
    assert names["Online"].is_on is False
    assert names["Online"].available is True
