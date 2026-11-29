"""Shared TCP server that devices (GEM / DashBox) push their packets to."""

from __future__ import annotations

import asyncio
import logging
import socket
from typing import TYPE_CHECKING

from siobrultech_protocols.gem.protocol import PacketProtocolMessage

from .protocol import GemProtocol

if TYPE_CHECKING:
    from .hub import GemHub

_LOGGER = logging.getLogger(__name__)

_FIRST_MESSAGE_TIMEOUT = 10


async def resolve_ipv4(host: str) -> set[str]:
    """Resolve a host name / address to the set of IPv4 addresses."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, None, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return {info[4][0] for info in infos}


class ListenServer:
    """One listening socket serving any number of config entries.

    Only connections whose source address belongs to a registered entry are
    accepted. This matters because the devices sit on another VLAN: nothing else
    should be able to inject readings through this port.
    """

    def __init__(self, port: int) -> None:
        self.port = port
        self._server: asyncio.Server | None = None
        self._hubs: dict[str, GemHub] = {}
        self._protocols: set[GemProtocol] = set()
        self._tasks: set[asyncio.Task[None]] = set()
        self._warned: set[str] = set()

    async def async_start(self) -> None:
        """Start listening."""
        loop = asyncio.get_running_loop()
        self._server = await loop.create_server(
            self._create_protocol, host="0.0.0.0", port=self.port, reuse_address=True
        )
        _LOGGER.info("Listening for GEM / DashBox packets on TCP port %s", self.port)

    @property
    def is_empty(self) -> bool:
        """Return True if no entry uses this server."""
        return not self._hubs

    def register(self, hub: GemHub, addresses: set[str]) -> None:
        """Route connections from the given addresses to a hub."""
        for address in addresses:
            existing = self._hubs.get(address)
            if existing is not None and existing is not hub:
                raise ValueError(f"{address} is already served on port {self.port}")
        for address in addresses:
            self._hubs[address] = hub

    def unregister(self, hub: GemHub) -> None:
        """Stop routing to a hub."""
        for address in [a for a, h in self._hubs.items() if h is hub]:
            del self._hubs[address]

    async def async_stop(self) -> None:
        """Close the socket and every open connection."""
        if self._server is not None:
            self._server.close()
        for protocol in list(self._protocols):
            protocol.close()
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        if self._server is not None:
            await self._server.wait_closed()
            self._server = None

    def _create_protocol(self) -> GemProtocol:
        queue: asyncio.Queue[PacketProtocolMessage] = asyncio.Queue()
        protocol = GemProtocol(queue)
        self._protocols.add(protocol)
        task = asyncio.get_running_loop().create_task(self._serve(protocol, queue))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return protocol

    async def _serve(
        self, protocol: GemProtocol, queue: asyncio.Queue[PacketProtocolMessage]
    ) -> None:
        try:
            try:
                await asyncio.wait_for(queue.get(), _FIRST_MESSAGE_TIMEOUT)
            except TimeoutError:
                return
            peer = protocol.peername
            hub = self._hubs.get(peer[0]) if peer else None
            if hub is None:
                address = peer[0] if peer else "unknown"
                if address not in self._warned:
                    self._warned.add(address)
                    _LOGGER.warning(
                        "Rejected connection from %s on port %s: not a configured device",
                        address,
                        self.port,
                    )
                return
            await hub.async_pump(protocol, queue)
        finally:
            protocol.close()
            self._protocols.discard(protocol)
