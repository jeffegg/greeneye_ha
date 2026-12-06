"""Connection hub: owns the TCP connection(s) to a GEM or DashBox."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any, TypeVar

from siobrultech_protocols.gem.protocol import (
    ConnectionLostMessage,
    PacketProtocolMessage,
    PacketReceivedMessage,
    ProtocolStateException,
)

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from . import api
from .const import (
    CONF_ALLOWED_NETWORKS,
    CONF_CONNECTION_MODE,
    CONF_CONTROL_HOST,
    CONF_CONTROL_PORT,
    CONF_DEVICE_TYPE,
    CONF_IGNORED_SERIALS,
    CONF_MONITORS,
    CONF_POLL_INTERVAL,
    CONF_RECONNECT_MAX,
    CONF_RECONNECT_MIN,
    CONNECT_TIMEOUT,
    CONNECTION_IDLE_TIMEOUT,
    DEFAULT_DEVICE_PORT,
    DEFAULT_POLL_INTERVAL,
    DEVICE_TYPE_GEM,
    DOMAIN,
    MODE_CONNECT,
    MODE_LISTEN,
    RECONNECT_MAX,
    RECONNECT_MIN,
    STALE_CHECK_INTERVAL,
)
from .listener import ListenServer, parse_networks, resolve_ipv4
from .monitor import GemMonitor
from .protocol import CMD_REQUEST_PACKET, GemProtocol, open_api_connection
from .settings import halved_channels

_LOGGER = logging.getLogger(__name__)

_T = TypeVar("_T")

_API_ERRORS = (OSError, TimeoutError, ValueError, EOFError, ProtocolStateException)

_STORE_VERSION = 1


def settings_store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    """Where the settings of the GEMs of one entry are remembered between runs."""
    return Store(hass, _STORE_VERSION, f"{DOMAIN}.{entry_id}")


class GemHub:
    """Receives packets from one config entry's device and maintains the monitors."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.device_type: str = entry.data[CONF_DEVICE_TYPE]
        self.mode: str = entry.data[CONF_CONNECTION_MODE]
        self.host: str = entry.data["host"]
        self.port: int = entry.data["port"]
        self.monitors: dict[int, GemMonitor] = {}

        self._protocols: set[GemProtocol] = set()
        self._api_protocols: dict[int, GemProtocol] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        self._unsub_stale: CALLBACK_TYPE | None = None
        self._server: ListenServer | None = None
        self._last_rx = time.monotonic()
        self._offline_logged = False
        self._issue_ids: set[str] = set()
        self._store: Store[dict[str, Any]] | None = None
        self._cache: dict[str, Any] = {}

        prefix = f"{DOMAIN}_{entry.entry_id}"
        self.signal_new_monitor = f"{prefix}_new_monitor"
        self.signal_hub = f"{prefix}_hub"
        self._signal_update_fmt = prefix + "_update_{}"

    # ------------------------------------------------------------------ helpers

    def signal_update(self, serial: int) -> str:
        """Dispatcher signal fired whenever a monitor changes."""
        return self._signal_update_fmt.format(serial)

    @property
    def connected(self) -> bool:
        """True while at least one connection to the device is open."""
        return bool(self._protocols)

    @property
    def options(self) -> dict[str, Any]:
        """Config entry options."""
        return dict(self.entry.options)

    def monitor_options(self, serial: int) -> dict[str, Any]:
        """Return the stored options of one monitor."""
        monitors = self.entry.options.get(CONF_MONITORS, {})
        return dict(monitors.get(str(serial), {}))

    def _ignored_serials(self) -> set[int]:
        return {int(s) for s in self.entry.options.get(CONF_IGNORED_SERIALS, []) if str(s).isdigit()}

    def _allowed_networks(self) -> list[ipaddress.IPv4Network]:
        """Extra source networks accepted in listen mode (invalid entries are skipped)."""
        text = str(self.entry.options.get(CONF_ALLOWED_NETWORKS, "") or "")
        try:
            return parse_networks(text)
        except ValueError:
            _LOGGER.warning("Ignoring invalid allowed networks %r", text)
            return []

    def _reconnect_bounds(self) -> tuple[int, int]:
        """Seconds to wait before the first and between later reconnect attempts."""
        try:
            low = int(self.entry.options.get(CONF_RECONNECT_MIN, RECONNECT_MIN))
            high = int(self.entry.options.get(CONF_RECONNECT_MAX, RECONNECT_MAX))
        except (TypeError, ValueError):
            return RECONNECT_MIN, RECONNECT_MAX
        low = max(1, low)
        return low, max(low, high)

    def _spawn(self, coro: Awaitable[Any], name: str) -> asyncio.Task[Any]:
        task = self.entry.async_create_background_task(self.hass, coro, name)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    # --------------------------------------------------------------- lifecycle

    async def async_start(self) -> None:
        """Begin receiving data."""
        self._store = settings_store(self.hass, self.entry.entry_id)
        self._cache = dict(await self._store.async_load() or {})
        if self.mode == MODE_LISTEN:
            await self._start_listening()
        else:
            self._spawn(self._connect_loop(), f"{DOMAIN} {self.host} connect loop")
        self._unsub_stale = async_track_time_interval(
            self.hass, self._async_check_stale, STALE_CHECK_INTERVAL
        )

    async def _start_listening(self) -> None:
        servers: dict[int, ListenServer] = self.hass.data.setdefault(DOMAIN, {}).setdefault(
            "servers", {}
        )
        try:
            addresses = await resolve_ipv4(self.host)
        except OSError as err:
            raise ConfigEntryNotReady(f"Cannot resolve {self.host}: {err}") from err

        server = servers.get(self.port)
        created = server is None
        if server is None:
            server = ListenServer(self.port)
            try:
                await server.async_start()
            except OSError as err:
                raise ConfigEntryNotReady(
                    f"Cannot listen on TCP port {self.port}: {err}"
                ) from err
            servers[self.port] = server
        try:
            server.register(self, addresses, self._allowed_networks())
        except ValueError as err:
            if created:
                await server.async_stop()
                servers.pop(self.port, None)
            raise ConfigEntryNotReady(str(err)) from err
        self._server = server

    async def async_stop(self) -> None:
        """Stop receiving data and release every resource."""
        if self._unsub_stale:
            self._unsub_stale()
            self._unsub_stale = None
        if self._server is not None:
            self._server.unregister(self)
            if self._server.is_empty:
                await self._server.async_stop()
                self.hass.data.get(DOMAIN, {}).get("servers", {}).pop(self._server.port, None)
            self._server = None
        for protocol in list(self._protocols):
            protocol.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._protocols.clear()
        self._api_protocols.clear()
        for issue_id in self._issue_ids:
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
        self._issue_ids.clear()

    # ------------------------------------------------------- connection (HA -> device)

    async def _connect_loop(self) -> None:
        loop = asyncio.get_running_loop()
        reconnect_min, reconnect_max = self._reconnect_bounds()
        delay = reconnect_min
        while True:
            queue: asyncio.Queue[PacketProtocolMessage] = asyncio.Queue()
            protocol = GemProtocol(queue)
            try:
                await asyncio.wait_for(
                    loop.create_connection(lambda p=protocol: p, host=self.host, port=self.port),
                    timeout=CONNECT_TIMEOUT,
                )
            except (OSError, TimeoutError) as err:
                if not self._offline_logged:
                    self._offline_logged = True
                    _LOGGER.warning(
                        "Cannot connect to %s:%s (%s); will keep retrying", self.host, self.port, err
                    )
                else:
                    _LOGGER.debug("Connect to %s:%s failed: %s", self.host, self.port, err)
                await asyncio.sleep(delay)
                delay = min(delay * 2, reconnect_max)
                continue

            delay = reconnect_min
            if self._offline_logged:
                self._offline_logged = False
                _LOGGER.info("Connection to %s:%s restored", self.host, self.port)

            poll_task: asyncio.Task[None] | None = None
            if self.device_type == DEVICE_TYPE_GEM:
                poll_task = asyncio.create_task(self._poll_loop(protocol))
            try:
                await self.async_pump(protocol, queue)
            finally:
                if poll_task:
                    poll_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await poll_task
                protocol.close()
            await asyncio.sleep(reconnect_min)

    async def _poll_loop(self, protocol: GemProtocol) -> None:
        """Ask the GEM for a packet whenever it has been silent for a while."""
        interval = int(self.entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))
        if interval <= 0:
            return
        while True:
            await asyncio.sleep(interval)
            if time.monotonic() - self._last_rx >= interval and protocol.connected:
                try:
                    protocol.write_raw(CMD_REQUEST_PACKET)
                except (OSError, EOFError):
                    return

    # ----------------------------------------------------------------- pumping

    async def async_pump(
        self, protocol: GemProtocol, queue: asyncio.Queue[PacketProtocolMessage]
    ) -> None:
        """Process messages of one connection until it ends."""
        self._protocols.add(protocol)
        self._last_rx = time.monotonic()
        self._notify_hub()
        _LOGGER.debug("Connection open with %s", protocol.peername)
        try:
            while True:
                try:
                    message = await asyncio.wait_for(queue.get(), CONNECTION_IDLE_TIMEOUT)
                except TimeoutError:
                    _LOGGER.warning(
                        "No data from %s for %s s, closing the connection",
                        self.host,
                        CONNECTION_IDLE_TIMEOUT,
                    )
                    return
                if isinstance(message, PacketReceivedMessage):
                    self._last_rx = time.monotonic()
                    try:
                        self._handle_packet(protocol, message)
                    except Exception:
                        _LOGGER.exception("Error while processing a packet")
                elif isinstance(message, ConnectionLostMessage):
                    return
        finally:
            self._protocols.discard(protocol)
            for serial in [s for s, p in self._api_protocols.items() if p is protocol]:
                del self._api_protocols[serial]
            protocol.close()
            self._notify_hub()
            _LOGGER.debug("Connection closed")

    @callback
    def _handle_packet(self, protocol: GemProtocol, message: PacketReceivedMessage) -> None:
        packet = message.packet
        serial = packet.device_id * 100000 + packet.serial_number
        if serial in self._ignored_serials():
            return

        monitor = self.monitors.get(serial)
        is_new = monitor is None
        if monitor is None:
            monitor = GemMonitor(serial)
            if cached := self._cache.get(str(serial)):
                monitor.apply_cached(cached)
            self.monitors[serial] = monitor
            _LOGGER.info("Discovered GEM %s (%s)", serial, packet.packet_format.name)
        monitor.halved_channels = halved_channels(self.monitor_options(serial))
        monitor.update_from_packet(packet)

        # Reuse the connection we opened ourselves for commands: GEMs accept few
        # simultaneous TCP clients. In listen mode the device opened the
        # connection, so commands go through a fresh connection to its server port.
        if self.device_type == DEVICE_TYPE_GEM and self.mode == MODE_CONNECT:
            self._api_protocols[serial] = protocol

        if is_new:
            self._spawn(self._async_announce(monitor), f"{DOMAIN} {serial} announce")
        else:
            async_dispatcher_send(self.hass, self.signal_update(serial))
        self._notify_hub()

    async def _async_announce(self, monitor: GemMonitor) -> None:
        """Publish a new monitor, once its settings (channel count etc.) are known."""
        if self.control_endpoint(monitor.serial) is not None:
            await self.async_refresh_settings(monitor)
        else:
            self._set_issue("dashbox_no_control_host", monitor.serial, True)
        async_dispatcher_send(self.hass, self.signal_new_monitor, monitor)
        self._notify_hub()

    @callback
    def _set_issue(self, kind: str, serial: int, active: bool) -> None:
        """Create or clear a repair issue about one monitor."""
        issue_id = f"{kind}_{self.entry.entry_id}_{serial}"
        if active:
            self._issue_ids.add(issue_id)
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=kind,
                translation_placeholders={"serial": str(serial), "name": self.entry.title},
            )
        elif issue_id in self._issue_ids:
            self._issue_ids.discard(issue_id)
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)

    @callback
    def _notify_hub(self) -> None:
        async_dispatcher_send(self.hass, self.signal_hub)

    @callback
    def _async_check_stale(self, _now: datetime) -> None:
        now = datetime.now(UTC)
        for monitor in self.monitors.values():
            if (
                monitor.available
                and monitor.last_seen is not None
                and (now - monitor.last_seen).total_seconds() > monitor.stale_after
            ):
                monitor.available = False
                _LOGGER.warning("No data from GEM %s for %.0f s", monitor.serial, monitor.stale_after)
                async_dispatcher_send(self.hass, self.signal_update(monitor.serial))

    # ---------------------------------------------------------------- control

    def control_endpoint(self, serial: int) -> tuple[str, int] | None:
        """Return where API commands for a GEM can be sent, if anywhere.

        A DashBox swallows API calls, so commands go straight to the GEM, whose
        address has to be provided by the user.
        """
        if self.device_type == DEVICE_TYPE_GEM:
            if self.mode == MODE_CONNECT:
                return (self.host, self.port)
            return (self.host, int(self.entry.data.get(CONF_CONTROL_PORT, DEFAULT_DEVICE_PORT)))
        host = self.monitor_options(serial).get(CONF_CONTROL_HOST)
        return (host, DEFAULT_DEVICE_PORT) if host else None

    @asynccontextmanager
    async def _api_protocol(self, serial: int) -> AsyncIterator[GemProtocol]:
        lock = self._locks.setdefault(serial, asyncio.Lock())
        async with lock:
            protocol = self._api_protocols.get(serial)
            if protocol is not None and protocol.connected:
                yield protocol
                return
            endpoint = self.control_endpoint(serial)
            if endpoint is None:
                raise HomeAssistantError(f"No control address is known for GEM {serial}")
            async with open_api_connection(*endpoint) as one_shot:
                yield one_shot

    async def async_call_api(
        self,
        monitor: GemMonitor,
        func: Callable[..., Awaitable[_T]],
        *args: Any,
        **kwargs: Any,
    ) -> _T:
        """Run an `api.*` coroutine function against a monitor."""
        try:
            async with self._api_protocol(monitor.serial) as protocol:
                return await func(protocol, monitor.serial, *args, **kwargs)
        except HomeAssistantError:
            raise
        except _API_ERRORS as err:
            raise HomeAssistantError(
                f"Command to GEM {monitor.serial} failed: {err or type(err).__name__}"
            ) from err

    async def async_refresh_settings(self, monitor: GemMonitor) -> None:
        """Read the device settings and publish them."""
        try:
            settings = await self.async_call_api(monitor, api.get_all_settings)
        except HomeAssistantError as err:
            _LOGGER.debug("Could not read settings of GEM %s: %s", monitor.serial, err)
            self._set_issue("settings_unreadable", monitor.serial, True)
            return
        if (snapshot := monitor.settings_snapshot()) is not None and self._store is not None:
            self._cache[str(monitor.serial)] = snapshot
            self._store.async_delay_save(lambda: dict(self._cache), 5)
        self._set_issue("settings_unreadable", monitor.serial, False)
        monitor.apply_settings(settings)
        async_dispatcher_send(self.hass, self.signal_update(monitor.serial))


type GemConfigEntry = ConfigEntry[GemHub]

