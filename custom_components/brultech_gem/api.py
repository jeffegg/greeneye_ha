"""GEM device API: settings, commands and the HTTP packet-destination setup."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiohttp
from siobrultech_protocols.gem import api as siobrultech_api
from siobrultech_protocols.gem.api import call_api
from siobrultech_protocols.gem.packets import PacketFormatType
from siobrultech_protocols.gem.protocol import ApiCall, BidirectionalProtocol

from .const import API_TIMEOUT, GEM_HTTP_PORT

_LOGGER = logging.getLogger(__name__)

_SETTINGS_PREFIX = "ALL\r\n"
_SETTINGS_MIN_LENGTH = 1542
_MAX_CT_TYPE = 255
_MAX_CT_RANGE = 15


@dataclass(frozen=True)
class GemSettings:
    """Subset of the settings block returned by ^^^RQSALL."""

    packet_format: PacketFormatType | None
    packet_send_interval: int
    num_channels: int
    temperature_unit: str  # "C" or "F"
    channel_net_metering: list[bool]
    ct_types: list[int]
    ct_ranges: list[int]


class _Reader:
    """Sequential reader over a bytes object."""

    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    def skip(self, count: int) -> None:
        self._pos += count

    def take(self, count: int) -> bytes:
        chunk = self._data[self._pos : self._pos + count]
        if len(chunk) != count:
            raise ValueError("Settings response too short")
        self._pos += count
        return chunk

    def byte(self) -> int:
        return self.take(1)[0]


def parse_all_settings(response: str) -> GemSettings | None:
    """Parse a ^^^RQSALL response. Returns None while the response is incomplete."""
    if len(response) < _SETTINGS_MIN_LENGTH:
        return None
    if not response.startswith(_SETTINGS_PREFIX):
        raise ValueError("Unexpected settings response")

    reader = _Reader(bytes.fromhex(response[len(_SETTINGS_PREFIX) :].replace(",", "")))

    reader.skip(1)
    channel_options = reader.take(48)
    ct_types = list(reader.take(48))
    ct_ranges: list[int] = []
    for value in reader.take(24):  # one nibble per CT
        ct_ranges.extend((value & 0x0F, (value & 0xF0) >> 4))
    reader.skip(2)  # PT type, PT range
    packet_format_int = reader.byte()
    packet_send_interval = reader.byte()
    # wifi reset timer, wifi missing response reset, cop timeout, xbee reset
    # timer, eng offset, com2 packet format, number of ECM-1240 to simulate
    reader.skip(7)
    reader.skip(48)  # channel packet options
    reader.skip(1)  # counter options
    reader.skip(1)  # temperature enable
    reader.skip(8 * 8)  # temperature ROM codes
    reader.skip(1)  # temperature channel enabled
    reader.skip(1)  # com2 missing response counter
    reader.skip(1)  # hardware modules installed
    num_channels = reader.byte()
    reader.skip(1)  # system options
    reader.skip(40)
    reader.skip(7)  # setup password
    reader.skip(1)  # current constant
    reader.skip(7)
    reader.skip(6)  # channels for HTTP put
    reader.skip(1)  # pulse counters for HTTP put
    reader.skip(1)  # temperature channels for HTTP put
    reader.skip(2)  # general packet options
    reader.skip(1)  # net metering options
    reader.skip(2)  # chunk size
    reader.skip(1)  # enabled pulse counters
    flags = reader.byte()

    try:
        packet_format: PacketFormatType | None = PacketFormatType(packet_format_int)
    except ValueError:
        packet_format = None

    return GemSettings(
        packet_format=packet_format,
        packet_send_interval=packet_send_interval,
        num_channels=num_channels,
        temperature_unit="F" if flags & 0x10 else "C",
        channel_net_metering=[bool(opt & 0x40 == 0) for opt in channel_options][:num_channels],
        ct_types=ct_types,
        ct_ranges=ct_ranges,
    )


_GET_ALL_SETTINGS = ApiCall[None, GemSettings](
    gem_formatter=lambda _: "^^^RQSALL",
    gem_parser=parse_all_settings,
    ecm_formatter=None,
    ecm_parser=None,
)
_SET_CT_TYPE = ApiCall[tuple[int, int], None](
    gem_formatter=lambda args: f"^^^C{args[0]:02}TYP{args[1]}",
    gem_parser=None,
    ecm_formatter=None,
    ecm_parser=None,
)
_SET_CT_RANGE = ApiCall[tuple[int, int], None](
    gem_formatter=lambda args: f"^^^C{args[0]:02}RNG{args[1]}",
    gem_parser=None,
    ecm_formatter=None,
    ecm_parser=None,
)
_RESET_ALL_COUNTERS = ApiCall[None, None](
    gem_formatter=lambda _: "^^^SYSRSTA",
    gem_parser=None,
    ecm_formatter=None,
    ecm_parser=None,
)
_RESET_PULSE_COUNTERS = ApiCall[None, None](
    gem_formatter=lambda _: "^^^SYSRSTP",
    gem_parser=None,
    ecm_formatter=None,
    ecm_parser=None,
)


async def get_serial_number(protocol: BidirectionalProtocol) -> int:
    """Ask the device for its serial number."""
    return await siobrultech_api.get_serial_number(protocol, timeout=API_TIMEOUT)


async def get_all_settings(protocol: BidirectionalProtocol, serial: int | None) -> GemSettings:
    """Fetch the device settings."""
    async with call_api(_GET_ALL_SETTINGS, protocol, serial, API_TIMEOUT) as call:
        return await call(None)


async def set_ct_type(
    protocol: BidirectionalProtocol, serial: int | None, channel: int, ct_type: int
) -> None:
    """Set the CT type of a (1-based) channel."""
    if not 1 <= channel <= 48:
        raise ValueError("channel must be 1..48")
    if not 0 <= ct_type <= _MAX_CT_TYPE:
        raise ValueError(f"CT type must be 0..{_MAX_CT_TYPE}")
    async with call_api(_SET_CT_TYPE, protocol, serial, API_TIMEOUT) as call:
        await call((channel, ct_type))


async def set_ct_range(
    protocol: BidirectionalProtocol, serial: int | None, channel: int, ct_range: int
) -> None:
    """Set the CT range of a (1-based) channel."""
    if not 1 <= channel <= 48:
        raise ValueError("channel must be 1..48")
    if not 0 <= ct_range <= _MAX_CT_RANGE:
        raise ValueError(f"CT range must be 0..{_MAX_CT_RANGE}")
    async with call_api(_SET_CT_RANGE, protocol, serial, API_TIMEOUT) as call:
        await call((channel, ct_range))


async def reset_counters(
    protocol: BidirectionalProtocol, serial: int | None, *, pulse_only: bool
) -> None:
    """Reset the energy and pulse counters (or only the pulse counters)."""
    api = _RESET_PULSE_COUNTERS if pulse_only else _RESET_ALL_COUNTERS
    async with call_api(api, protocol, serial, API_TIMEOUT) as call:
        await call(None)


async def set_packet_send_interval(
    protocol: BidirectionalProtocol, serial: int | None, seconds: int
) -> None:
    """Set how often the device sends packets."""
    await siobrultech_api.set_packet_send_interval(
        protocol, seconds, serial_number=serial, timeout=API_TIMEOUT
    )


async def set_packet_format(
    protocol: BidirectionalProtocol, serial: int | None, packet_format: PacketFormatType
) -> None:
    """Set the primary packet format."""
    await siobrultech_api.set_packet_format(
        protocol, packet_format, serial_number=serial, timeout=API_TIMEOUT
    )


async def set_date_and_time(
    protocol: BidirectionalProtocol, serial: int | None, when: datetime
) -> None:
    """Set the device clock (naive local time)."""
    await siobrultech_api.set_date_and_time(
        protocol, when.replace(tzinfo=None), serial_number=serial, timeout=API_TIMEOUT
    )


async def set_packet_destination(
    session: aiohttp.ClientSession,
    gem_host: str,
    dest_host: str,
    dest_port: int,
    *,
    http_port: int = GEM_HTTP_PORT,
) -> None:
    """Point the GEM at a new packet destination using its HTTP setup interface."""
    if not 1 <= dest_port <= 65535:
        raise ValueError("Invalid destination port")
    base = f"http://{gem_host}:{http_port}"
    timeout = aiohttp.ClientTimeout(total=15)
    _LOGGER.debug("%s: Setting packet destination to %s:%s", gem_host, dest_host, dest_port)
    params: dict[str, Any] = {"DNS": dest_host, "PTH": str(dest_port)}
    async with session.get(f"{base}/1", params=params, timeout=timeout) as resp:
        await resp.read()
        resp.raise_for_status()
    # The GEM web UI takes a while to commit; the reference implementation waits
    # 20 seconds before leaving setup mode.
    await asyncio.sleep(20)
    async with session.get(f"{base}/z", timeout=timeout) as resp:
        await resp.read()
        resp.raise_for_status()
