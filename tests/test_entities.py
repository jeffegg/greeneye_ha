"""Entity platforms against a stubbed hass."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from custom_components.brultech_gem import binary_sensor, button, number, select, sensor
from custom_components.brultech_gem.const import (
    CONF_CONNECTION_MODE,
    CONF_DEVICE_TYPE,
    DEVICE_TYPE_DASHBOX,
    DEVICE_TYPE_GEM,
    MODE_CONNECT,
)
from custom_components.brultech_gem.hub import GemHub

from .helpers import make_packet, settings_response
from custom_components.brultech_gem.api import parse_all_settings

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
    assert len(await setup_platform(number, gem_hub, monkeypatch)) == 1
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

    (interval,) = await setup_platform(number, hub, monkeypatch)
    assert interval.available is False and interval.native_value is None  # settings unknown yet
    await interval.async_set_native_value(30)
    assert calls[-1] == ("set_packet_send_interval", (30,), {})
    assert interval.native_value == 30
    assert interval.available is True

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
    assert not any(e.available for e in entities)
