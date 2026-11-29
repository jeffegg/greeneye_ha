"""Helpers to build GEM binary packets and settings responses."""

from __future__ import annotations

from datetime import datetime

from siobrultech_protocols.gem.packets import BIN48_NET_TIME, Packet


def make_packet(
    *,
    serial: int = 4567,
    device_id: int = 1,
    seconds: int = 1000,
    voltage: float = 120.5,
    absolute: dict[int, int] | None = None,
    polarized: dict[int, int] | None = None,
    currents: dict[int, float] | None = None,
    pulses: list[int] | None = None,
    temps: list[float | None] | None = None,
) -> Packet:
    """Build a BIN48-NET-TIME packet; channel numbers in the dicts are 1-based."""
    abs_ws = [0] * 48
    pol_ws = [0] * 48
    amps = [0.0] * 48
    for ch, value in (absolute or {}).items():
        abs_ws[ch - 1] = value
    for ch, value in (polarized or {}).items():
        pol_ws[ch - 1] = value
    for ch, value in (currents or {}).items():
        amps[ch - 1] = value
    return Packet(
        packet_format=BIN48_NET_TIME,
        voltage=voltage,
        absolute_watt_seconds=abs_ws,
        polarized_watt_seconds=pol_ws,
        currents=amps,
        device_id=device_id,
        serial_number=serial,
        seconds=seconds,
        pulse_counts=pulses or [0, 0, 0, 0],
        temperatures=temps or [None] * 8,
        time_stamp=datetime(2026, 1, 1, 12, 0, 0),
    )


def encode_packet(packet: Packet) -> bytes:
    """Serialise a packet exactly like a GEM would put it on the wire."""
    return BIN48_NET_TIME.format(packet)


def settings_response(
    *,
    num_channels: int = 32,
    packet_format: int = 4,
    send_interval: int = 10,
    fahrenheit: bool = False,
    ct_type: int = 2,
    ct_range: int = 3,
) -> str:
    """Build a ^^^RQSALL response matching the documented layout."""
    data = bytearray(800)
    for i in range(48):
        data[1 + i] = 0x00  # channel options: bit 6 clear => net metering
        data[49 + i] = ct_type
    for i in range(24):
        data[97 + i] = (ct_range << 4) | ct_range
    data[123] = packet_format
    data[124] = send_interval
    data[249] = num_channels
    data[320] = 0x10 if fahrenheit else 0x00
    return "ALL\r\n" + data.hex().upper()
