"""Entity platforms against a stubbed hass."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.brultech_gem import binary_sensor, button, number, select, sensor
from custom_components.brultech_gem.api import parse_all_settings
from custom_components.brultech_gem.const import (
    CONF_CONNECTION_MODE,
    CONF_DEVICE_TYPE,
    DEVICE_TYPE_DASHBOX,
    DEVICE_TYPE_GEM,
    MODE_CONNECT,
)
from custom_components.brultech_gem.hub import GemHub

from .helpers import make_packet, settings_response

SERIAL = 1004567


def make_hub(device_type: str = DEVICE_TYPE_GEM, options: dict[str, Any] | None = None) -> GemHub:
    entry = SimpleNamespace(
        entry_id="e1",
        title="GEM 10.230.0.110",
        data={
            CONF_DEVICE_TYPE: device_type,
            CONF_CONNECTION_MODE: MODE_CONNECT,
            "host": "10.230.0.110",
            "port": 8000,
        },
        options=options or {},
        async_on_unload=lambda cb: None,
    )
    hub = GemHub(SimpleNamespace(data={}), entry)
    hub.monitor = None
    return hub


async def setup_platform(module: Any, hub: GemHub, monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    monkeypatch.setattr(module, "async_dispatcher_connect", lambda *a, **k: (lambda: None), raising=False)
    added: list[Any] = []
    hub.entry.runtime_data = hub
    await module.async_setup_entry(hub.hass, hub.entry, lambda ents: added.extend(ents))
    return added


def feed(hub: GemHub) -> None:
    from custom_components.brultech_gem.monitor import GemMonitor

    monitor = GemMonitor(SERIAL)
    monitor.update_from_packet(make_packet(seconds=0, absolute={1: 0, 2: 0}, pulses=[0, 0, 0, 0], temps=[20.0] + [None] * 7))
    monitor.update_from_packet(
        make_packet(seconds=10, absolute={1: 36_000, 2: 7200}, pulses=[100, 0, 0, 0], temps=[20.5] + [None] * 7)
    )
    hub.monitors[SERIAL] = monitor


async def test_sensors_values_and_unique_ids(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub(
        options={
            "temperature_unit": "F",
            "monitors": {
                str(SERIAL): {
                    "channel_names": {"1": "Dryer"},
                    "pulse": {
                        "1": {"name": "Water", "unit": "gal", "per_pulse": 0.5, "time_unit": "min", "device_class": "water"}
                    },
                }
            },
        }
    )
    feed(hub)
    entities = await setup_platform(sensor, hub, monkeypatch)
    by_name = {e.name: e for e in entities}

    assert by_name["Dryer power"].native_value == 3600
    assert by_name["Dryer energy"].native_value == pytest.approx(0.01)
    assert by_name["Channel 2 power"].native_value == 720
    assert by_name["Voltage"].native_value == pytest.approx(120.5)
    count = by_name["Water"]
    assert count.native_value == 50  # 100 pulses * 0.5 gal
    assert count.device_class == "water"
    rate = by_name["Water rate"]
    assert rate.native_unit_of_measurement == "gal/min"
    assert rate.native_value == pytest.approx(10 * 0.5 * 60)  # 10 pulses/s
    temp = by_name["Temperature 1"]
    assert temp.native_value == 20.5
    assert temp.native_unit_of_measurement == "°F"

    ids = [e.unique_id for e in entities]
    assert len(ids) == len(set(ids))
    assert all(i.startswith(f"e1_{SERIAL}_") for i in ids)
    # Channels without activity are not created
    assert not any("Channel 3" in e.name for e in entities)
    assert by_name["Dryer power"].device_info["via_device"] == ("brultech_gem", "e1")


async def test_binary_sensor_reports_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub()
    entities = await setup_platform(binary_sensor, hub, monkeypatch)
    assert entities[0].is_on is False


async def test_controls_only_where_commands_can_be_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    gem_hub = make_hub()
    feed(gem_hub)
    assert len(await setup_platform(button, gem_hub, monkeypatch)) == 4
    assert len(await setup_platform(number, gem_hub, monkeypatch)) == 5  # interval + CT type/range x 2
    assert len(await setup_platform(select, gem_hub, monkeypatch)) == 1

    dashbox = make_hub(DEVICE_TYPE_DASHBOX)
    feed(dashbox)
    assert await setup_platform(button, dashbox, monkeypatch) == []
    assert await setup_platform(number, dashbox, monkeypatch) == []

    controllable = make_hub(
        DEVICE_TYPE_DASHBOX, {"monitors": {str(SERIAL): {"control_host": "10.230.0.110"}}}
    )
    feed(controllable)
    assert len(await setup_platform(button, controllable, monkeypatch)) == 4


async def test_number_select_and_buttons_send_commands(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub()
    feed(hub)
    monitor = hub.monitors[SERIAL]
    calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    async def fake_call(mon: Any, func: Any, *args: Any, **kwargs: Any) -> None:
        calls.append((func.__name__, args, kwargs))

    async def fake_refresh(mon: Any) -> None:
        mon.apply_settings(parse_all_settings(settings_response(send_interval=30, packet_format=5)))

    monkeypatch.setattr(hub, "async_call_api", fake_call)
    monkeypatch.setattr(hub, "async_refresh_settings", fake_refresh)

    interval, *cts = await setup_platform(number, hub, monkeypatch)
    assert interval.available is False and interval.native_value is None  # settings unknown yet
    await interval.async_set_native_value(30)
    assert calls[-1] == ("set_packet_send_interval", (30,), {})
    assert interval.native_value == 30
    assert interval.available is True

    ct = {e.unique_id.split("_", 2)[2]: e for e in cts}
    assert ct["ch2_ct_type"].native_value == 2 and ct["ch2_ct_range"].native_value == 3
    assert ct["ch2_ct_type"].entity_registry_enabled_default is False
    await ct["ch2_ct_type"].async_set_native_value(5)
    assert calls[-1] == ("set_ct_type", (2, 5), {})
    await ct["ch1_ct_range"].async_set_native_value(7)
    assert calls[-1] == ("set_ct_range", (1, 7), {})

    (fmt,) = await setup_platform(select, hub, monkeypatch)
    await fmt.async_select_option("BIN48-NET")
    assert calls[-1][0] == "set_packet_format"
    assert fmt.current_option == "BIN48-NET"

    buttons = {b.entity_description.key: b for b in await setup_platform(button, hub, monkeypatch)}
    await buttons["reset_all"].async_press()
    assert calls[-1] == ("reset_counters", (), {"pulse_only": False})
    await buttons["reset_pulse"].async_press()
    assert calls[-1] == ("reset_counters", (), {"pulse_only": True})
    await buttons["sync_time"].async_press()
    assert calls[-1][0] == "set_date_and_time"
    assert monitor.available


async def test_entities_unavailable_when_monitor_stale(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub()
    feed(hub)
    entities = await setup_platform(sensor, hub, monkeypatch)
    hub.monitors[SERIAL].available = False
    # The "last packet" diagnostic stays available to show when the GEM went silent.
    assert not any(e.available for e in entities if not isinstance(e, sensor.GemLastPacketSensor))


async def test_channel_sensor_set(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub()
    feed(hub)
    entities = await setup_platform(sensor, hub, monkeypatch)
    by_name = {e.name: e for e in entities}
    assert by_name["Channel 1 current"].entity_registry_enabled_default is True
    assert by_name["Channel 1 apparent power"].entity_registry_enabled_default is False
    assert by_name["Channel 1 power factor"].entity_registry_enabled_default is False
    assert by_name["Channel 1 energy consumed"].state_class == "total_increasing"
    assert by_name["Channel 1 energy consumed"].native_value == pytest.approx(0.01)
    # produced energy only exists for net-metering channels, which are unknown here
    assert "Channel 1 energy produced" not in by_name
    # single channels have no leg sensors
    assert not any("leg" in name for name in by_name)


async def test_merged_240v_sensors(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub(
        options={
            "monitors": {
                str(SERIAL): {"merged_channels": [{"channels": [1, 2], "name": "Dryer"}]}
            }
        }
    )
    feed(hub)
    entities = await setup_platform(sensor, hub, monkeypatch)
    by_name = {e.name: e for e in entities}

    assert by_name["Dryer power"].native_value == 3600 + 720
    assert by_name["Dryer energy"].native_value == pytest.approx(0.012)
    assert by_name["Dryer current"].native_value == 0
    assert by_name["Dryer leg 1 power"].native_value == 3600
    assert by_name["Dryer leg 2 power"].native_value == 720
    assert by_name["Dryer leg 1 power"].entity_registry_enabled_default is False
    assert "Dryer leg 1 current" in by_name and "Dryer leg 2 current" in by_name
    # the legs are no longer exposed on their own
    assert "Channel 1 power" not in by_name and "Channel 2 power" not in by_name

    ids = [e.unique_id for e in entities]
    assert len(ids) == len(set(ids))
    assert f"e1_{SERIAL}_m1_2_power" in ids
    assert f"e1_{SERIAL}_m1_2_leg1_current" in ids


async def test_merged_pairs_that_do_not_exist_are_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub(
        options={
            "monitors": {
                str(SERIAL): {
                    "merged_channels": [
                        {"channels": [1, 99]},
                        {"channels": [2, 2]},
                        {"channels": ["x", 1]},
                    ]
                }
            }
        }
    )
    feed(hub)
    names = {e.name for e in await setup_platform(sensor, hub, monkeypatch)}
    assert "Channel 1 power" in names and "Channel 2 power" in names


async def test_channels_appear_when_they_become_active(monkeypatch: pytest.MonkeyPatch) -> None:
    from custom_components.brultech_gem.monitor import GemMonitor

    hub = make_hub()
    monitor = GemMonitor(SERIAL)
    monitor.update_from_packet(make_packet(seconds=0, absolute={}))
    hub.monitors[SERIAL] = monitor
    listeners: list[Any] = []
    monkeypatch.setattr(
        sensor,
        "async_dispatcher_connect",
        lambda _h, signal, cb: listeners.append((signal, cb)) or (lambda: None),
    )
    added: list[Any] = []
    hub.entry.runtime_data = hub
    await sensor.async_setup_entry(hub.hass, hub.entry, lambda ents: added.extend(ents))
    assert not any("power" in e.name for e in added)  # nothing active yet

    monitor.update_from_packet(make_packet(seconds=10, absolute={3: 10_000}))
    for signal, callback in listeners:
        if signal == hub.signal_update(SERIAL):
            callback()
    assert any(e.name == "Channel 3 power" for e in added)
    count = len(added)
    for signal, callback in listeners:  # not added twice
        if signal == hub.signal_update(SERIAL):
            callback()
    assert len(added) == count


def _unmetered_hub() -> GemHub:
    hub = make_hub(options={"monitors": {str(SERIAL): {"main_channel": 1}}})
    feed(hub)
    return hub


async def test_unmetered_power_and_energy(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _unmetered_hub()
    entities = await setup_platform(sensor, hub, monkeypatch)
    by_name = {e.name: e for e in entities}
    power, energy = by_name["Unmetered power"], by_name["Unmetered energy"]
    assert power.native_value == 3600 - 720
    assert energy.native_value == 0  # accumulates from now on
    assert energy.state_class == "total_increasing"
    # the main channel is not counted as one of the circuits it is compared with
    assert "Channel 1 power" in by_name

    monitor = hub.monitors[SERIAL]
    energy.async_write_ha_state = lambda: None
    monitor.update_from_packet(make_packet(seconds=20, absolute={1: 72_000, 2: 14_400}))
    energy._handle_update()
    # main added 36000 Ws, channel 2 added 7200 Ws: 28800 Ws = 0.008 kWh left over
    assert energy.native_value == pytest.approx(0.008)
    energy._handle_update()  # same packet again: nothing added twice
    assert energy.native_value == pytest.approx(0.008)


async def test_unmetered_energy_never_decreases(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = _unmetered_hub()
    entities = await setup_platform(sensor, hub, monkeypatch)
    energy = {e.name: e for e in entities}["Unmetered energy"]
    energy.async_write_ha_state = lambda: None
    # channel 2 reports more than the main channel (CT mismatch): clamp at zero
    hub.monitors[SERIAL].update_from_packet(make_packet(seconds=20, absolute={1: 37_000, 2: 40_000}))
    energy._handle_update()
    assert energy.native_value == 0


async def test_no_unmetered_sensors_without_main_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    hub = make_hub()
    feed(hub)
    names = {e.name for e in await setup_platform(sensor, hub, monkeypatch)}
    assert not any(name.startswith("Unmetered") for name in names)


async def test_diagnostics_redacts_hosts() -> None:
    from custom_components.brultech_gem.diagnostics import async_get_config_entry_diagnostics

    hub = make_hub(
        DEVICE_TYPE_DASHBOX, {"monitors": {str(SERIAL): {"control_host": "10.230.0.110"}}}
    )
    feed(hub)
    hub.entry.runtime_data = hub
    result = await async_get_config_entry_diagnostics(hub.hass, hub.entry)
    assert result["entry"]["data"]["host"] == "**REDACTED**"
    assert result["entry"]["options"]["monitors"][str(SERIAL)]["control_host"] == "**REDACTED**"
    (monitor,) = result["monitors"]
    assert monitor["serial"] == SERIAL
    assert monitor["packets_received"] == 2
    assert monitor["enabled_channels"] == [1, 2]
    assert monitor["last_packet"]["absolute_watt_seconds"][0] == 36_000
    assert "10.230.0.110" not in str(result)
