"""Options / config flow steps with minimal stand-ins for Home Assistant."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
import voluptuous_serialize

from homeassistant.helpers import config_validation as cv

from custom_components.brultech_gem.config_flow import (
    BrultechGemConfigFlow,
    BrultechGemOptionsFlow,
)
from custom_components.brultech_gem.const import (
    CONF_CONNECTION_MODE,
    CONF_DEVICE_TYPE,
    DEVICE_TYPE_DASHBOX,
    DEVICE_TYPE_GEM,
    MODE_CONNECT,
)
from custom_components.brultech_gem.hub import GemHub
from custom_components.brultech_gem.monitor import GemMonitor

from .helpers import make_packet

SERIAL = 1004567


def serializable(result: dict[str, Any]) -> None:
    """The frontend must be able to serialise every form we show."""
    if result.get("data_schema") is not None:
        voluptuous_serialize.convert(result["data_schema"], custom_serializer=cv.custom_serializer)


def make_flow(device_type: str = DEVICE_TYPE_GEM, options: dict[str, Any] | None = None):
    entry = SimpleNamespace(
        entry_id="e1",
        title="t",
        data={
            CONF_DEVICE_TYPE: device_type,
            CONF_CONNECTION_MODE: MODE_CONNECT,
            "host": "10.230.0.110",
            "port": 8000,
        },
        options=options or {},
    )
    hub = GemHub(SimpleNamespace(data={}), entry)
    monitor = GemMonitor(SERIAL)
    monitor.update_from_packet(
        make_packet(absolute={1: 10, 2: 20}, pulses=[5, 0, 0, 0], temps=[21.5] + [None] * 7)
    )
    hub.monitors[SERIAL] = monitor
    entry.runtime_data = hub

    flow = BrultechGemOptionsFlow()
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_known_entry=lambda _id: entry)
    )
    flow.handler = "e1"
    flow.flow_id = "f1"
    return flow, entry, hub


async def test_options_flow_does_not_assign_config_entry() -> None:
    """Regression for: property 'config_entry' of OptionsFlow object has no setter."""
    flow, entry, _ = make_flow()
    assert flow.config_entry is entry
    result = await flow.async_step_init()
    assert result["type"] == "menu"
    assert set(result["menu_options"]) == {"general", "monitor_select", "packet_destination"}


async def test_init_aborts_when_not_loaded() -> None:
    flow, entry, _ = make_flow()
    del entry.runtime_data
    result = await flow.async_step_init()
    assert result["type"] == "abort"


async def test_general_step() -> None:
    flow, *_ = make_flow()
    form = await flow.async_step_general()
    serializable(form)
    done = await flow.async_step_general(
        {"poll_interval": 20, "temperature_unit": "F", "ignored_serials": "1, 2 x3"}
    )
    assert done["type"] == "create_entry"
    assert done["data"]["poll_interval"] == 20
    assert done["data"]["temperature_unit"] == "F"
    assert done["data"]["ignored_serials"] == ["1", "2"]


async def test_general_step_extra_options(monkeypatch) -> None:
    flow, _entry, _ = make_flow()
    enabled: list[bool] = []
    monkeypatch.setattr(flow, "_enable_optional_entities", lambda: enabled.append(True))
    base = {"poll_interval": 20, "temperature_unit": "auto", "ignored_serials": ""}

    bad = await flow.async_step_general({**base, "reconnect_min": 60, "reconnect_max": 5})
    assert bad["errors"] == {"reconnect_max": "invalid_reconnect"}
    bad = await flow.async_step_general(
        {**base, "reconnect_min": 5, "reconnect_max": 60, "allowed_networks": "nope"}
    )
    assert bad["errors"] == {"allowed_networks": "invalid_networks"}

    done = await flow.async_step_general(
        {
            **base,
            "reconnect_min": 5,
            "reconnect_max": 60,
            "allowed_networks": "10.230.0.0/24",
            "extra_sensors": True,
        }
    )
    assert done["type"] == "create_entry"
    assert done["data"]["extra_sensors"] is True
    assert done["data"]["reconnect_min"] == 5
    assert done["data"]["allowed_networks"] == "10.230.0.0/24"
    assert enabled == [True]


async def test_alerts_step() -> None:
    flow, *_ = make_flow()
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    serializable(await flow.async_step_alerts())
    base = {"running_watts": 20, "voltage_min": 110, "voltage_max": 130}

    bad = await flow.async_step_alerts({**base, "max_amps": "x", "max_watts": ""})
    assert bad["errors"] == {"base": "invalid_limits"}
    bad = await flow.async_step_alerts({**base, "voltage_min": 140, "max_amps": "", "max_watts": ""})
    assert bad["errors"] == {"base": "invalid_voltage_range"}

    done = await flow.async_step_alerts({**base, "max_amps": "3=20", "max_watts": "3=2500, 4=100"})
    saved = done["data"]["monitors"][str(SERIAL)]
    assert saved["max_amps"] == {"3": 20.0}
    assert saved["max_watts"] == {"3": 2500.0, "4": 100.0}
    assert saved["running_watts"] == 20


async def test_channels_and_names() -> None:
    flow, *_ = make_flow()
    select = await flow.async_step_monitor_select()
    serializable(select)
    menu = await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    assert menu["type"] == "menu"
    assert menu["menu_options"] == [
        "channels",
        "merged_channels",
        "rescan_channels",
        "alerts",
        "pulses",
        "temperatures",
        "ct_settings",
    ]

    form = await flow.async_step_channels()
    serializable(form)
    names = await flow.async_step_channels({"channels": ["1", "2"], "main_channel": "1"})
    serializable(names)
    done = await flow.async_step_channel_names({"Channel 1": "Mains", "Channel 2": " "})
    assert done["data"]["monitors"][str(SERIAL)]["enabled_channels"] == [1, 2]
    assert done["data"]["monitors"][str(SERIAL)]["channel_names"] == {"1": "Mains"}
    assert done["data"]["monitors"][str(SERIAL)]["main_channel"] == 1


async def test_main_channel_can_be_cleared() -> None:
    flow, *_ = make_flow(options={"monitors": {str(SERIAL): {"main_channel": 1}}})
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    form = await flow.async_step_channels()
    schema = {str(k): k for k in form["data_schema"].schema}
    assert schema["main_channel"].default() == "1"
    await flow.async_step_channels({"channels": ["1"], "main_channel": "none"})
    done = await flow.async_step_channel_names({"Channel 1": ""})
    assert "main_channel" not in done["data"]["monitors"][str(SERIAL)]


async def test_merged_channels_step() -> None:
    flow, *_ = make_flow()
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    serializable(await flow.async_step_merged_channels())

    bad = await flow.async_step_merged_channels({"merged_channels": "1+1"})
    assert bad["errors"] == {"base": "invalid_merged"}
    bad = await flow.async_step_merged_channels({"merged_channels": "1+2, 2+3"})
    assert bad["errors"] == {"base": "overlapping_channels"}
    bad = await flow.async_step_merged_channels({"merged_channels": "1+99"})
    assert bad["errors"] == {"base": "invalid_merged"}
    bad = await flow.async_step_merged_channels({"merged_channels": "hello"})
    assert bad["errors"] == {"base": "invalid_merged"}
    bad = await flow.async_step_merged_channels({"merged_channels": "", "halved_channels": "0"})
    assert bad["errors"] == {"base": "invalid_halved"}
    bad = await flow.async_step_merged_channels({"merged_channels": "1+2", "halved_channels": "2"})
    assert bad["errors"] == {"base": "overlapping_channels"}

    done = await flow.async_step_merged_channels(
        {"merged_channels": "1+2=Dryer", "halved_channels": "3"}
    )
    assert done["type"] == "create_entry"
    assert done["data"]["monitors"][str(SERIAL)]["merged_channels"] == [
        {"channels": [1, 2], "name": "Dryer"}
    ]
    assert done["data"]["monitors"][str(SERIAL)]["halved_channels"] == [3]


async def test_merged_channels_prefilled_and_removable() -> None:
    flow, *_ = make_flow(
        options={
            "monitors": {
                str(SERIAL): {
                    "merged_channels": [{"channels": [1, 2], "name": "Dryer"}],
                    "halved_channels": [3],
                }
            }
        }
    )
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    form = await flow.async_step_merged_channels()
    keys = {str(k): k for k in form["data_schema"].schema}
    assert keys["merged_channels"].default() == "1+2=Dryer"
    assert keys["halved_channels"].default() == "3"
    done = await flow.async_step_merged_channels({"merged_channels": "", "halved_channels": ""})
    assert "merged_channels" not in done["data"]["monitors"][str(SERIAL)]
    assert "halved_channels" not in done["data"]["monitors"][str(SERIAL)]


async def test_rescan_forgets_selection_and_removes_stale_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from custom_components.brultech_gem import config_flow

    unique = lambda suffix: f"e1_{SERIAL}_{suffix}"  # noqa: E731
    entries = [
        SimpleNamespace(entity_id="sensor.keep_power", unique_id=unique("ch1_power")),
        SimpleNamespace(entity_id="sensor.stale_power", unique_id=unique("ch7_power")),
        SimpleNamespace(entity_id="sensor.stale_ct", unique_id=unique("ch7_ct_type")),
        SimpleNamespace(entity_id="sensor.voltage", unique_id=unique("voltage")),
        SimpleNamespace(entity_id="sensor.other", unique_id="e1_555_ch7_power"),
    ]
    removed: list[str] = []
    registry = SimpleNamespace(async_remove=removed.append)
    monkeypatch.setattr(
        config_flow,
        "er",
        SimpleNamespace(
            async_get=lambda _hass: registry,
            async_entries_for_config_entry=lambda _reg, _id: entries,
        ),
    )
    flow, *_ = make_flow(
        options={"monitors": {str(SERIAL): {"enabled_channels": [1, 2, 7], "channel_names": {"1": "Main"}}}}
    )
    monitor = flow._hub.monitors[SERIAL]
    monitor.update_from_packet(make_packet(seconds=1010, absolute={1: 10_000, 2: 50}))
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})

    confirm = await flow.async_step_rescan_channels()
    assert confirm["type"] == "form"
    assert removed == []
    done = await flow.async_step_rescan_channels({})
    assert done["type"] == "create_entry"
    options = done["data"]["monitors"][str(SERIAL)]
    assert "enabled_channels" not in options
    assert options["channel_names"] == {"1": "Main"}
    assert sorted(removed) == ["sensor.stale_ct", "sensor.stale_power"]


async def test_temperatures() -> None:
    flow, *_ = make_flow()
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    serializable(await flow.async_step_temperatures())
    serializable(await flow.async_step_temperatures({"temperatures": ["1"]}))
    done = await flow.async_step_temperature_names({"Temperature 1": "Attic"})
    assert done["data"]["monitors"][str(SERIAL)]["temp_names"] == {"1": "Attic"}


async def test_pulses_walk_each_selected_counter() -> None:
    flow, *_ = make_flow()
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    serializable(await flow.async_step_pulses())
    first = await flow.async_step_pulses({"pulses": ["1", "3"]})
    serializable(first)
    assert first["description_placeholders"]["number"] == "1"
    second = await flow.async_step_pulse(
        {"name": "Water", "unit": "gal", "per_pulse": 0.1, "time_unit": "min", "device_class": "water"}
    )
    assert second["description_placeholders"]["number"] == "3"
    bad = await flow.async_step_pulse(
        {"name": "x", "unit": "x", "per_pulse": 0, "time_unit": "s", "device_class": "none"}
    )
    assert bad["errors"] == {"per_pulse": "invalid_per_pulse"}
    done = await flow.async_step_pulse(
        {"name": "Gas", "unit": "ft³", "per_pulse": 1.0, "time_unit": "h", "device_class": "gas"}
    )
    saved = done["data"]["monitors"][str(SERIAL)]
    assert saved["enabled_pulse"] == [1, 3]
    assert saved["pulse"]["1"]["unit"] == "gal"
    assert saved["pulse"]["3"]["time_unit"] == "h"


async def test_dashbox_menu_offers_control_host_instead_of_ct_settings() -> None:
    flow, *_ = make_flow(DEVICE_TYPE_DASHBOX)
    menu = await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    assert "control_host" in menu["menu_options"]
    assert "ct_settings" not in menu["menu_options"]

    flow, *_ = make_flow(
        DEVICE_TYPE_DASHBOX, {"monitors": {str(SERIAL): {"control_host": "10.230.0.110"}}}
    )
    menu = await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    assert "ct_settings" in menu["menu_options"]
    serializable(await flow.async_step_control_host())


async def test_ct_and_packet_destination_forms_serialize() -> None:
    flow, *_ = make_flow()
    await flow.async_step_monitor_select({"monitor": str(SERIAL)})
    serializable(await flow.async_step_ct_settings())
    values = await flow.async_step_ct_settings({"channel": "2"})
    serializable(values)
    serializable(await flow.async_step_packet_destination())


async def test_config_flow_forms_serialize() -> None:
    flow = BrultechGemConfigFlow()
    serializable(await flow.async_step_user())
    for device in (DEVICE_TYPE_GEM, DEVICE_TYPE_DASHBOX):
        for mode in ("connect", "listen"):
            flow._device_type, flow._mode = device, mode
            serializable({"data_schema": flow._device_schema()})
