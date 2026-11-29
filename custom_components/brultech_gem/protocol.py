"""Low level TCP protocol for GEM / DashBox streams."""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from siobrultech_protocols.gem.protocol import (
    ApiType,
    BidirectionalProtocol,
    PacketProtocolMessage,
)

from .const import CONNECT_TIMEOUT

# GEM command that makes the device emit one packet immediately.
CMD_REQUEST_PACKET = "^^^APISPK"


def enable_keepalive(transport: asyncio.BaseTransport) -> None:
    """Enable TCP keepalive so firewalls between VLANs do not silently drop us."""
    sock = transport.get_extra_info("socket")
    if sock is None:
        return
    with contextlib.suppress(OSError, AttributeError):
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        if hasattr(socket, "TCP_KEEPIDLE"):
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPIDLE, 30)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPINTVL, 10)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_KEEPCNT, 4)


class GemProtocol(BidirectionalProtocol):
    """BidirectionalProtocol with a few helpers."""

    def __init__(self, queue: asyncio.Queue[PacketProtocolMessage]) -> None:
        # We only target GEMs (BIN32/BIN48 packets). Setting the API type up
        # front lets us issue API calls before the first packet has arrived.
        super().__init__(queue, api_type=ApiType.GEM)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        """Enable keepalive, then continue with the base implementation."""
        enable_keepalive(transport)
        super().connection_made(transport)

    @property
    def peername(self) -> tuple[str, int] | None:
        """Return the (host, port) of the remote end, if connected."""
        if self._transport is None:
            return None
        peer = self._transport.get_extra_info("peername")
        if peer is None:
            return None
        return (peer[0], peer[1])

    @property
    def connected(self) -> bool:
        """Return True if the underlying transport is open."""
        return self._transport is not None

    def write_raw(self, data: str) -> None:
        """Write a command to the device without waiting for a response."""
        self._ensure_write_transport().write(data.encode())


async def _drain(queue: asyncio.Queue[PacketProtocolMessage]) -> None:
    while True:
        await queue.get()


@asynccontextmanager
async def open_api_connection(host: str, port: int) -> AsyncIterator[GemProtocol]:
    """Open a short lived connection to a GEM for issuing API calls."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[PacketProtocolMessage] = asyncio.Queue()
    protocol = GemProtocol(queue)
    drain = asyncio.create_task(_drain(queue))
    try:
        await asyncio.wait_for(
            loop.create_connection(lambda: protocol, host=host, port=port),
            timeout=CONNECT_TIMEOUT,
        )
        yield protocol
    finally:
        protocol.close()
        drain.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drain
