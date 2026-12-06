"""Parsing and validation of the merged (240 V) channel option."""

from __future__ import annotations

import pytest

from custom_components.brultech_gem.monitor import GemMonitor
from custom_components.brultech_gem.settings import (
    exposed_channels,
    format_halved,
    format_merged,
    halved_channels,
    main_channel,
    merged_specs,
    metered_sources,
    parse_halved,
    parse_merged,
    single_channels,
)

from .helpers import make_packet


def test_parse_merged_accepts_several_syntaxes() -> None:
    assert parse_merged("") == []
    assert parse_merged("1+2") == [{"channels": [1, 2], "name": ""}]
    assert parse_merged(" 1 + 2 = Dryer ; 3+4=Oven range\n5+6") == [
        {"channels": [1, 2], "name": "Dryer"},
        {"channels": [3, 4], "name": "Oven range"},
        {"channels": [5, 6], "name": ""},
    ]


@pytest.mark.parametrize("text", ["1", "1+", "a+b", "1+1", "0+2", "1+49", "1+2+3", "1-2"])
def test_parse_merged_rejects_garbage(text: str) -> None:
    with pytest.raises(ValueError, match="invalid_merged"):
        parse_merged(text)


def test_parse_merged_rejects_overlap() -> None:
    with pytest.raises(ValueError, match="merged_overlap"):
        parse_merged("1+2, 2+3")


def test_format_merged_round_trips() -> None:
    options = {"merged_channels": parse_merged("1+2=Dryer, 3+4")}
    assert format_merged(options) == "1+2=Dryer, 3+4"
    assert parse_merged(format_merged(options)) == options["merged_channels"]


def test_parse_halved_and_round_trip() -> None:
    assert parse_halved("") == []
    assert parse_halved(" 5 ;3,  7\n1") == [1, 3, 5, 7]
    options = {"halved_channels": parse_halved("3, 5")}
    assert format_halved(options) == "3, 5"
    assert halved_channels(options) == {3, 5}


@pytest.mark.parametrize("text", ["a", "0", "49", "3+4", "3=5", "3, 3", "-1"])
def test_parse_halved_rejects_garbage(text: str) -> None:
    with pytest.raises(ValueError, match="invalid_halved"):
        parse_halved(text)


def _monitor() -> GemMonitor:
    monitor = GemMonitor(1)
    monitor.update_from_packet(make_packet(seconds=0))
    monitor.update_from_packet(make_packet(seconds=10, absolute={1: 5000, 2: 5000, 5: 5000}))
    return monitor


def test_merged_legs_are_not_exposed_twice() -> None:
    monitor = _monitor()
    options = {"merged_channels": [{"channels": [1, 2]}, {"channels": [2, 5]}]}
    specs = merged_specs(monitor, options)
    assert [s.numbers for s in specs] == [(1, 2)]  # the overlapping pair is dropped
    assert specs[0].name == "Channels 1+2"
    assert single_channels(monitor, options) == [5]
    assert exposed_channels(monitor, options) == [1, 2, 5]


def test_main_channel_is_validated() -> None:
    monitor = _monitor()
    assert main_channel(monitor, {}) is None
    assert main_channel(monitor, {"main_channel": "none"}) is None
    assert main_channel(monitor, {"main_channel": 1}) == 1
    assert main_channel(monitor, {"main_channel": "2"}) == 2
    assert main_channel(monitor, {"main_channel": 99}) is None
    assert main_channel(monitor, {"main_channel": "x"}) is None


def test_metered_sources_exclude_the_main_channel() -> None:
    monitor = _monitor()
    options = {"main_channel": 1}
    assert metered_sources(monitor, options) == [(2,), (5,)]
    merged = {"main_channel": 1, "merged_channels": [{"channels": [2, 5]}]}
    assert metered_sources(monitor, merged) == [(2, 5)]
