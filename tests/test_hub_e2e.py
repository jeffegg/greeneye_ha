"""End-to-end tests of the hub / listener / protocol against a fake GEM over real TCP.

Home Assistant itself cannot be fully started on every platform, so the hub is
exercised with a very small stand-in for ``hass`` and the config entry.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.brultech_gem import hub as hub_module
from custom_components.brultech_gem.const import (
    CONF_CONNECTION_MODE,
    CONF_DEVICE_TYPE,
    CONF_IGNORED_SERIALS,
    CONF_MONITORS,
    DEVICE_TYPE_DASHBOX,
    DEVICE_TYPE_GEM,
    DOMAIN,
    MODE_CONNECT,
    MODE_LISTEN,
)

from .helpers import encode_packet, make_packet, settings_response

SERIAL = 1004567


class FakeGem:
    """A tiny GEM: streams packets and answers a few API commands."""

    def __init__(self, serial: int = SERIAL, interval: int = 10) -> None:
        self.serial = serial
        self.interval = interval
        self.clients: list[asyncio.StreamWriter] = []
        self.commands: list[str] = []
        self.server: asyncio.Server | None = None
        self.port = 0
        self._seconds = 1000

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        for writer in self.clients:
            writer.close()
        if self.server:
            self.server.close()
            await self.server.wait_closed()

    def packet(self, **kwargs: Any) -> bytes:
        self._seconds += self.interval
        device_id, serial_number = divmod(self.serial, 100000)
        return encode_packet(
            make_packet(
                device_id=device_id, serial=serial_number, seconds=self._seconds, **kwargs
            )
        )

    async def push(self, **kwargs: Any) -> None:
        data = self.packet(**kwargs)
        for writer in self.clients:
            writer.write(data)
            await writer.drain()

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.clients.append(writer)
        try:
            while data := await reader.read(1024):
                text = data.decode(errors="ignore")
                self.commands.append(text)
                if "RQSSRN" in text:
                    writer.write(f"{self.serial}\r\n".encode())
                if "RQSALL" in text:
                    writer.write(settings_response().encode())
                if "APISPK" in text:
                    writer.write(self.packet(absolute={1: 100}))
                await writer.drain()
        except ConnectionError:
            pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Env:
    """Bundle of fakes plus the dispatcher log."""

    def __init__(self) -> None:
        self.hass = SimpleNamespace(data={})
        self.signals: list[str] = []


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> Env:
    environment = Env()
    monkeypatch.setattr(
        hub_module, "async_dispatcher_send", lambda _h, signal, *a: environment.signals.append(signal)
    )
    monkeypatch.setattr(hub_module, "async_track_time_interval", lambda *a, **k: (lambda: None))
    return environment


def make_hub(
    env: Env,
    *,
    device_type: str,
    mode: str,
    host: str,
    port: int,
    entry_id: str = "entry1",
    **options: Any,
):
    tasks: list[asyncio.Task[Any]] = []

    def create_task(_hass: Any, coro: Any, name: str) -> asyncio.Task[Any]:
        task = asyncio.get_running_loop().create_task(coro, name=name)
        tasks.append(task)
        return task

    entry = SimpleNamespace(
        entry_id=entry_id,
        title=f"test {entry_id}",
        data={
            CONF_DEVICE_TYPE: device_type,
            CONF_CONNECTION_MODE: mode,
            "host": host,
            "port": port,
        },
        options=options,
        async_create_background_task=create_task,
    )
    return hub_module.GemHub(env.hass, entry)


async def wait_for(condition: Callable[[], bool], timeout: float = 10) -> None:
    async def _loop() -> None:
        while not condition():
            await asyncio.sleep(0.05)

    await asyncio.wait_for(_loop(), timeout)


async def test_connect_mode_gem_receives_packets_and_settings(env: Env) -> None:
    gem = FakeGem()
    await gem.start()
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=gem.port)
    try:
        await hub.async_start()
        await wait_for(lambda: gem.clients)  # HA initiated the connection
        await gem.push(absolute={1: 3_600_000})
        await wait_for(lambda: SERIAL in hub.monitors)
        assert hub.connected

        await gem.push(absolute={1: 3_600_000 + 100_000})  # 100000 Ws in 10 s
        await wait_for(lambda: hub.monitors[SERIAL].channels[0].watts is not None)
        assert hub.monitors[SERIAL].channels[0].watts == 10_000

        # commands over the same connection, settings read automatically on discovery,
        # and entities are only announced once the settings are known
        await wait_for(lambda: hub.monitors[SERIAL].settings is not None, timeout=15)
        await wait_for(lambda: hub.signal_new_monitor in env.signals)
        assert hub.monitors[SERIAL].settings.packet_send_interval == 10
        assert any("RQSALL" in c for c in gem.commands)
    finally:
        await hub.async_stop()
        await gem.stop()
    assert not hub.connected


async def test_connect_mode_reconnects_after_drop(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hub_module, "RECONNECT_MIN", 0.2)
    gem = FakeGem()
    await gem.start()
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=gem.port)
    try:
        await hub.async_start()
        await wait_for(lambda: hub.connected)
        for writer in list(gem.clients):
            writer.close()
        gem.clients.clear()
        await wait_for(lambda: not hub.connected)
        await wait_for(lambda: hub.connected)  # came back by itself
    finally:
        await hub.async_stop()
        await gem.stop()


async def test_connect_mode_unreachable_does_not_raise(env: Env) -> None:
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=free_port())
    await hub.async_start()
    await asyncio.sleep(0.5)
    assert not hub.connected
    await hub.async_stop()


async def test_listen_mode_accepts_configured_device_only(env: Env) -> None:
    port = free_port()
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_LISTEN, host="127.0.0.1", port=port)
    other = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_LISTEN, host="127.0.0.2", port=port)
    other.entry.entry_id = "entry2"
    try:
        await hub.async_start()
        await other.async_start()  # shares the same listen port
        assert env.hass.data[DOMAIN]["servers"][port] is hub._server is other._server

        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        gem = FakeGem()
        writer.write(gem.packet(absolute={1: 5}))
        await writer.drain()
        await wait_for(lambda: SERIAL in hub.monitors)
        assert not other.monitors  # packet was routed by source address
        writer.close()
    finally:
        await other.async_stop()
        await hub.async_stop()
    assert port not in env.hass.data[DOMAIN]["servers"]


async def test_listen_mode_rejects_unknown_source(env: Env) -> None:
    port = free_port()
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_LISTEN, host="127.0.0.2", port=port)
    try:
        await hub.async_start()
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(FakeGem().packet(absolute={1: 5}))
        await writer.drain()
        # Closed by the server (a reset on some platforms).
        with contextlib.suppress(ConnectionResetError):
            assert await asyncio.wait_for(reader.read(10), 5) == b""
        assert not hub.monitors
        writer.close()
    finally:
        await hub.async_stop()


async def test_dashbox_multiple_gems_and_control_host(
    env: Env, monkeypatch: pytest.MonkeyPatch, issues: dict[str, Any]
) -> None:
    gem_a = FakeGem(serial=1004567)  # directly controllable (control_host)
    gem_b = FakeGem(serial=1009999)
    dashbox = FakeGem()
    await gem_a.start()
    await dashbox.start()
    monkeypatch.setattr(hub_module, "DEFAULT_DEVICE_PORT", gem_a.port)
    hub = make_hub(
        env,
        device_type=DEVICE_TYPE_DASHBOX,
        mode=MODE_CONNECT,
        host="127.0.0.1",
        port=dashbox.port,
        **{CONF_MONITORS: {str(gem_a.serial): {"control_host": "127.0.0.1"}}},
    )
    try:
        await hub.async_start()
        await wait_for(lambda: dashbox.clients)
        await dashbox.push(absolute={1: 1})  # serial of dashbox fake: 1004567
        dashbox.serial = gem_b.serial
        await dashbox.push(absolute={1: 1})  # serial 1009999 (same stream)
        await wait_for(lambda: {gem_a.serial, gem_b.serial} <= set(hub.monitors))

        assert hub.control_endpoint(gem_a.serial) == ("127.0.0.1", gem_a.port)
        assert hub.control_endpoint(gem_b.serial) is None  # no control host: read only

        await wait_for(lambda: hub.monitors[gem_a.serial].settings is not None, timeout=15)
        assert hub.monitors[gem_b.serial].settings is None
        assert any("RQSALL" in c for c in gem_a.commands)
        assert not any("RQSALL" in c for c in dashbox.commands)  # DashBox never gets commands
        # the GEM without a command address gets a repair issue, the other one does not
        await wait_for(lambda: hub.signal_new_monitor in env.signals)
        assert f"dashbox_no_control_host_entry1_{gem_b.serial}" in issues
        assert f"dashbox_no_control_host_entry1_{gem_a.serial}" not in issues
    finally:
        await hub.async_stop()
        await gem_a.stop()
        await dashbox.stop()
    assert not issues  # cleaned up when the entry stops


async def test_ignored_serials(env: Env) -> None:
    gem = FakeGem()
    await gem.start()
    hub = make_hub(
        env,
        device_type=DEVICE_TYPE_GEM,
        mode=MODE_CONNECT,
        host="127.0.0.1",
        port=gem.port,
        **{CONF_IGNORED_SERIALS: [str(SERIAL)]},
    )
    try:
        await hub.async_start()
        await wait_for(lambda: gem.clients)
        await gem.push(absolute={1: 1})
        await asyncio.sleep(0.3)
        assert not hub.monitors
    finally:
        await hub.async_stop()
        await gem.stop()


async def test_unreadable_settings_raise_and_clear_repair_issue(
    env: Env, monkeypatch: pytest.MonkeyPatch, issues: dict[str, Any]
) -> None:
    gem = FakeGem()
    await gem.start()
    hub = make_hub(env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=gem.port)
    try:
        await hub.async_start()
        await wait_for(lambda: gem.clients)
        await gem.push(absolute={1: 1})
        await wait_for(lambda: SERIAL in hub.monitors)
        await wait_for(lambda: hub.monitors[SERIAL].settings is not None, timeout=15)
        assert not issues

        async def failing(*_args: Any, **_kwargs: Any) -> Any:
            raise hub_module.HomeAssistantError("no answer")

        original = hub.async_call_api
        monkeypatch.setattr(hub, "async_call_api", failing)
        await hub.async_refresh_settings(hub.monitors[SERIAL])
        assert f"settings_unreadable_entry1_{SERIAL}" in issues
        monkeypatch.setattr(hub, "async_call_api", original)
        await hub.async_refresh_settings(hub.monitors[SERIAL])
        assert not issues
    finally:
        await hub.async_stop()
        await gem.stop()


async def test_two_gems_in_connect_mode_stay_separate(env: Env) -> None:
    """Two entries (two GEMs on different VLANs) never mix their data."""
    gem_a, gem_b = FakeGem(serial=1004567), FakeGem(serial=1009999)
    await gem_a.start()
    await gem_b.start()
    hub_a = make_hub(
        env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=gem_a.port, entry_id="a"
    )
    hub_b = make_hub(
        env, device_type=DEVICE_TYPE_GEM, mode=MODE_CONNECT, host="127.0.0.1", port=gem_b.port, entry_id="b"
    )
    try:
        await hub_a.async_start()
        await hub_b.async_start()
        await wait_for(lambda: gem_a.clients and gem_b.clients)
        for _ in range(2):
            await gem_a.push(absolute={1: 3_600_000})
            await gem_b.push(absolute={2: 7_200_000})
        await wait_for(lambda: gem_a.serial in hub_a.monitors and gem_b.serial in hub_b.monitors)
        assert set(hub_a.monitors) == {gem_a.serial}
        assert set(hub_b.monitors) == {gem_b.serial}
        assert hub_a.monitors[gem_a.serial].channels[0].absolute_ws == 3_600_000
        assert hub_b.monitors[gem_b.serial].channels[1].absolute_ws == 7_200_000
        assert hub_a.signal_update(1) != hub_b.signal_update(1)
        assert hub_a.signal_new_monitor != hub_b.signal_new_monitor
    finally:
        await hub_a.async_stop()
        await hub_b.async_stop()
        await gem_a.stop()
        await gem_b.stop()


async def test_two_listen_entries_share_a_port_and_route_by_source(env: Env) -> None:
    port = free_port()
    hub_a = make_hub(
        env, device_type=DEVICE_TYPE_GEM, mode=MODE_LISTEN, host="127.0.0.1", port=port, entry_id="a"
    )
    hub_b = make_hub(
        env, device_type=DEVICE_TYPE_GEM, mode=MODE_LISTEN, host="127.0.0.2", port=port, entry_id="b"
    )
    writers = []
    try:
        await hub_a.async_start()
        await hub_b.async_start()
        for source, serial in (("127.0.0.1", 1004567), ("127.0.0.2", 1009999)):
            _reader, writer = await asyncio.open_connection(
                "127.0.0.1", port, local_addr=(source, 0)
            )
            writers.append(writer)
            writer.write(FakeGem(serial=serial).packet(absolute={1: 5}))
            await writer.drain()
        await wait_for(lambda: hub_a.monitors and hub_b.monitors)
        assert set(hub_a.monitors) == {1004567}
        assert set(hub_b.monitors) == {1009999}
    finally:
        for writer in writers:
            writer.close()
        await hub_a.async_stop()
        await hub_b.async_stop()
