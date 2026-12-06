"""Config and options flow for Brultech GEM / DashBox."""

from __future__ import annotations

import logging
import socket
from typing import Any

import voluptuous as vol
from aiohttp import ClientError

from homeassistant.components.network import async_get_source_ip
from homeassistant.config_entries import (
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er, selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from . import api
from .const import (
    CONF_ALLOWED_NETWORKS,
    CONF_CHANNEL_NAMES,
    CONF_CONNECTION_MODE,
    CONF_CONTROL_HOST,
    CONF_CONTROL_PORT,
    CONF_DEVICE_TYPE,
    CONF_ENABLED_CHANNELS,
    CONF_ENABLED_PULSE,
    CONF_ENABLED_TEMPS,
    CONF_EXTRA_SENSORS,
    CONF_HALVED,
    CONF_IGNORED_SERIALS,
    CONF_MAIN_CHANNEL,
    CONF_MAX_AMPS,
    CONF_MAX_WATTS,
    CONF_MERGED,
    CONF_MONITORS,
    CONF_POLL_INTERVAL,
    CONF_PULSE,
    CONF_PULSE_DEVICE_CLASS,
    CONF_PULSE_NAME,
    CONF_PULSE_PER_PULSE,
    CONF_PULSE_TIME_UNIT,
    CONF_PULSE_UNIT,
    CONF_RECONNECT_MAX,
    CONF_RECONNECT_MIN,
    CONF_RUNNING_WATTS,
    CONF_TEMP_NAMES,
    CONF_TEMPERATURE_UNIT,
    CONF_VOLTAGE_MAX,
    CONF_VOLTAGE_MIN,
    DEFAULT_DEVICE_PORT,
    DEFAULT_LISTEN_PORT,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_RUNNING_WATTS,
    DEFAULT_VOLTAGE_MAX,
    DEFAULT_VOLTAGE_MIN,
    DEVICE_TYPE_DASHBOX,
    DEVICE_TYPE_GEM,
    DOMAIN,
    MODE_CONNECT,
    MODE_LISTEN,
    NUM_PULSE_COUNTERS,
    RECONNECT_MAX,
    RECONNECT_MIN,
    TIME_UNITS,
)
from .hub import GemHub
from .listener import parse_networks, resolve_ipv4
from .protocol import open_api_connection
from .settings import (
    enabled_channels,
    enabled_pulses,
    enabled_temps,
    exposed_channels,
    format_halved,
    format_limits,
    format_merged,
    main_channel,
    parse_halved,
    parse_limits,
    parse_merged,
    pulse_options,
)

_LOGGER = logging.getLogger(__name__)

_CONNECT_ERRORS = (OSError, TimeoutError)

_PORT = vol.All(vol.Coerce(int), vol.Range(min=1, max=65535))


def _text(multiline: bool = False) -> selector.TextSelector:
    return selector.TextSelector(selector.TextSelectorConfig(multiline=multiline))


def _dropdown(options: list[str], *, key: str | None = None, multiple: bool = False):
    config: dict[str, Any] = {
        "options": options,
        "multiple": multiple,
        "mode": selector.SelectSelectorMode.LIST if multiple else selector.SelectSelectorMode.DROPDOWN,
    }
    if key is not None:
        config["translation_key"] = key
    return selector.SelectSelector(selector.SelectSelectorConfig(**config))


async def _check_device(host: str, port: int, device_type: str) -> int | None:
    """Connect to the device; for a GEM also read its serial number."""
    async with open_api_connection(host, port) as protocol:
        if device_type == DEVICE_TYPE_GEM:
            return await api.get_serial_number(protocol)
    return None


def _title(device_type: str, host: str) -> str:
    return f"{'DashBox' if device_type == DEVICE_TYPE_DASHBOX else 'GEM'} {host}"


class BrultechGemConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the initial setup and reconfiguration."""

    VERSION = 1

    def __init__(self) -> None:
        self._device_type = DEVICE_TYPE_GEM
        self._mode = MODE_CONNECT

    @staticmethod
    @callback
    def async_get_options_flow(config_entry) -> BrultechGemOptionsFlow:
        """Return the options flow (note: it must not set config_entry itself)."""
        return BrultechGemOptionsFlow()

    # ------------------------------------------------------------------ setup

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the kind of device and how to talk to it."""
        if user_input is not None:
            self._device_type = user_input[CONF_DEVICE_TYPE]
            self._mode = user_input[CONF_CONNECTION_MODE]
            return await self.async_step_device()
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_DEVICE_TYPE, default=DEVICE_TYPE_GEM): _dropdown(
                        [DEVICE_TYPE_GEM, DEVICE_TYPE_DASHBOX], key="device_type"
                    ),
                    vol.Required(CONF_CONNECTION_MODE, default=MODE_CONNECT): _dropdown(
                        [MODE_CONNECT, MODE_LISTEN], key="connection_mode"
                    ),
                }
            ),
        )

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the address (and port) matching the chosen mode."""
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = user_input[CONF_PORT]
            error = await self._validate(host, port, user_input.get(CONF_CONTROL_PORT))
            if error is None:
                await self.async_set_unique_id(f"{self._device_type}_{host.lower()}")
                self._abort_if_unique_id_configured()
                data = {
                    CONF_DEVICE_TYPE: self._device_type,
                    CONF_CONNECTION_MODE: self._mode,
                    CONF_HOST: host,
                    CONF_PORT: port,
                }
                if user_input.get(CONF_CONTROL_PORT):
                    data[CONF_CONTROL_PORT] = user_input[CONF_CONTROL_PORT]
                return self.async_create_entry(title=_title(self._device_type, host), data=data)
            errors["base"] = error
        return self.async_show_form(
            step_id="device",
            data_schema=self.add_suggested_values_to_schema(
                self._device_schema(), user_input or {}
            ),
            description_placeholders={"device": self._device_type, "mode": self._mode},
            errors=errors,
        )

    def _device_schema(self, current: dict[str, Any] | None = None) -> vol.Schema:
        current = current or {}
        default_port = DEFAULT_DEVICE_PORT if self._mode == MODE_CONNECT else DEFAULT_LISTEN_PORT
        fields: dict[Any, Any] = {
            vol.Required(CONF_HOST, default=current.get(CONF_HOST, vol.UNDEFINED)): _text(),
            vol.Required(CONF_PORT, default=current.get(CONF_PORT, default_port)): _PORT,
        }
        if self._mode == MODE_LISTEN and self._device_type == DEVICE_TYPE_GEM:
            fields[
                vol.Required(
                    CONF_CONTROL_PORT, default=current.get(CONF_CONTROL_PORT, DEFAULT_DEVICE_PORT)
                )
            ] = _PORT
        return vol.Schema(fields)

    async def _validate(
        self, host: str, port: int, control_port: int | None, *, exclude_entry_id: str | None = None
    ) -> str | None:
        """Return an error key or None."""
        if self._mode == MODE_CONNECT:
            try:
                await _check_device(host, port, self._device_type)
            except _CONNECT_ERRORS:
                return "cannot_connect"
            except Exception:
                _LOGGER.debug("Device did not answer correctly", exc_info=True)
                return "cannot_communicate"
            return None

        try:
            await resolve_ipv4(host)
        except OSError:
            return "invalid_host"
        servers = self.hass.data.get(DOMAIN, {}).get("servers", {})
        if port in servers:
            return None
        for entry in self._async_current_entries():
            if (
                entry.entry_id != exclude_entry_id
                and entry.data.get(CONF_CONNECTION_MODE) == MODE_LISTEN
                and entry.data.get(CONF_PORT) == port
            ):
                return None  # shares the port with another device, that is supported

        def _can_bind() -> bool:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                try:
                    sock.bind(("0.0.0.0", port))
                except OSError:
                    return False
                return True

        if not await self.hass.async_add_executor_job(_can_bind):
            return "port_in_use"
        return None

    # ------------------------------------------------------------ reconfigure

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the address or port of an existing entry."""
        entry = self._get_reconfigure_entry()
        self._device_type = entry.data[CONF_DEVICE_TYPE]
        self._mode = entry.data[CONF_CONNECTION_MODE]
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            error = await self._validate(
                host,
                user_input[CONF_PORT],
                user_input.get(CONF_CONTROL_PORT),
                exclude_entry_id=entry.entry_id,
            )
            if error is None:
                unique_id = f"{self._device_type}_{host.lower()}"
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_update_reload_and_abort(
                    entry,
                    unique_id=unique_id,
                    title=_title(self._device_type, host),
                    data_updates={
                        CONF_HOST: host,
                        CONF_PORT: user_input[CONF_PORT],
                        **(
                            {CONF_CONTROL_PORT: user_input[CONF_CONTROL_PORT]}
                            if CONF_CONTROL_PORT in user_input
                            else {}
                        ),
                    },
                )
            errors["base"] = error
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self._device_schema(user_input or dict(entry.data)),
            errors=errors,
        )


class BrultechGemOptionsFlow(OptionsFlowWithReload):
    """Edit options. Reads ``self.config_entry`` (a read-only property); never assigns it."""

    _serial: int | None = None
    _channel: int | None = None
    _queue: list[int] | None = None
    _pending: dict[str, Any] | None = None

    # -------------------------------------------------------------- helpers

    @property
    def _hub(self) -> GemHub | None:
        runtime = getattr(self.config_entry, "runtime_data", None)
        return runtime if isinstance(runtime, GemHub) else None

    def _options(self) -> dict[str, Any]:
        options = dict(self.config_entry.options)
        options[CONF_MONITORS] = {k: dict(v) for k, v in options.get(CONF_MONITORS, {}).items()}
        return options

    def _save_monitor(self, **updates: Any) -> dict[str, Any]:
        options = self._options()
        assert self._serial is not None
        options[CONF_MONITORS].setdefault(str(self._serial), {}).update(updates)
        return options

    @property
    def _monitor(self):
        hub = self._hub
        assert hub is not None and self._serial is not None
        return hub.monitors[self._serial]

    def _monitor_opts(self) -> dict[str, Any]:
        hub = self._hub
        assert hub is not None and self._serial is not None
        return hub.monitor_options(self._serial)

    # ----------------------------------------------------------------- menu

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Top level menu."""
        if self._hub is None:
            return self.async_abort(reason="not_loaded")
        return self.async_show_menu(
            step_id="init", menu_options=["general", "monitor_select", "packet_destination"]
        )

    async def async_step_general(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Polling, temperature unit, ignored GEMs, optional sensors and network options."""
        options = self._options()
        errors: dict[str, str] = {}
        if user_input is not None:
            networks = user_input.get(CONF_ALLOWED_NETWORKS, "").strip()
            if networks:
                try:
                    parse_networks(networks)
                except ValueError:
                    errors[CONF_ALLOWED_NETWORKS] = "invalid_networks"
            reconnect_min = user_input.get(CONF_RECONNECT_MIN, RECONNECT_MIN)
            reconnect_max = user_input.get(CONF_RECONNECT_MAX, RECONNECT_MAX)
            if reconnect_min > reconnect_max:
                errors[CONF_RECONNECT_MAX] = "invalid_reconnect"
            if not errors:
                options[CONF_POLL_INTERVAL] = user_input[CONF_POLL_INTERVAL]
                unit = user_input[CONF_TEMPERATURE_UNIT]
                if unit == "auto":
                    options.pop(CONF_TEMPERATURE_UNIT, None)
                else:
                    options[CONF_TEMPERATURE_UNIT] = unit
                ignored = [s for s in user_input.get(CONF_IGNORED_SERIALS, "").replace(",", " ").split() if s.isdigit()]
                options[CONF_IGNORED_SERIALS] = ignored
                options[CONF_RECONNECT_MIN] = reconnect_min
                options[CONF_RECONNECT_MAX] = reconnect_max
                if networks:
                    options[CONF_ALLOWED_NETWORKS] = networks
                else:
                    options.pop(CONF_ALLOWED_NETWORKS, None)
                extra = bool(user_input.get(CONF_EXTRA_SENSORS))
                if extra and not self.config_entry.options.get(CONF_EXTRA_SENSORS):
                    self._enable_optional_entities()
                options[CONF_EXTRA_SENSORS] = extra
                return self.async_create_entry(data=options)
        fields: dict[Any, Any] = {
            vol.Required(
                CONF_POLL_INTERVAL,
                default=options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
            ): vol.All(vol.Coerce(int), vol.Range(min=0, max=600)),
            vol.Required(
                CONF_TEMPERATURE_UNIT, default=options.get(CONF_TEMPERATURE_UNIT, "auto")
            ): _dropdown(["auto", "C", "F"]),
            vol.Optional(
                CONF_IGNORED_SERIALS,
                default=" ".join(str(s) for s in options.get(CONF_IGNORED_SERIALS, [])),
            ): _text(),
            vol.Required(
                CONF_EXTRA_SENSORS, default=bool(options.get(CONF_EXTRA_SENSORS, False))
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_RECONNECT_MIN, default=options.get(CONF_RECONNECT_MIN, RECONNECT_MIN)
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=3600)),
            vol.Required(
                CONF_RECONNECT_MAX, default=options.get(CONF_RECONNECT_MAX, RECONNECT_MAX)
            ): vol.All(vol.Coerce(int), vol.Range(min=1, max=3600)),
        }
        if self.config_entry.data.get(CONF_CONNECTION_MODE) == MODE_LISTEN:
            fields[
                vol.Optional(
                    CONF_ALLOWED_NETWORKS, default=options.get(CONF_ALLOWED_NETWORKS, "")
                )
            ] = _text()
        return self.async_show_form(
            step_id="general", data_schema=vol.Schema(fields), errors=errors
        )

    def _enable_optional_entities(self) -> None:
        """Turn on the entities the integration disabled by default."""
        registry = er.async_get(self.hass)
        for entity in er.async_entries_for_config_entry(registry, self.config_entry.entry_id):
            if entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION:
                registry.async_update_entity(entity.entity_id, disabled_by=None)

    # -------------------------------------------------------------- monitors

    async def async_step_monitor_select(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick which GEM to configure."""
        hub = self._hub
        assert hub is not None
        if not hub.monitors:
            return self.async_abort(reason="no_monitors")
        if user_input is not None:
            self._serial = int(user_input["monitor"])
            return await self.async_step_monitor_menu()
        return self.async_show_form(
            step_id="monitor_select",
            data_schema=vol.Schema(
                {
                    vol.Required("monitor"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=str(s), label=f"GEM {s}")
                                for s in sorted(hub.monitors)
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_monitor_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """What to configure for the selected GEM."""
        hub = self._hub
        assert hub is not None and self._serial is not None
        menu = ["channels", "merged_channels", "rescan_channels", "alerts", "pulses", "temperatures"]
        if hub.device_type == DEVICE_TYPE_DASHBOX:
            menu.append("control_host")
        if hub.control_endpoint(self._serial) is not None:
            menu.append("ct_settings")
        return self.async_show_menu(
            step_id="monitor_menu",
            menu_options=menu,
            description_placeholders={"serial": str(self._serial)},
        )

    # ---- channels

    async def async_step_channels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which channels become entities."""
        monitor = self._monitor
        opts = self._monitor_opts()
        if user_input is not None:
            self._queue = sorted(int(n) for n in user_input["channels"])
            self._pending = {CONF_MAIN_CHANNEL: user_input.get(CONF_MAIN_CHANNEL, "none")}
            return await self.async_step_channel_names()
        numbers = [str(n) for n in range(1, monitor.num_channels + 1)]
        current_main = main_channel(monitor, opts)
        return self.async_show_form(
            step_id="channels",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "channels", default=[str(n) for n in enabled_channels(monitor, opts)]
                    ): _dropdown(numbers, multiple=True),
                    vol.Required(
                        CONF_MAIN_CHANNEL,
                        default="none" if current_main is None else str(current_main),
                    ): _dropdown(["none", *numbers]),
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    async def async_step_channel_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the selected channels."""
        opts = self._monitor_opts()
        queue = self._queue or []
        if user_input is not None:
            names = {
                str(n): user_input[f"Channel {n}"].strip()
                for n in queue
                if user_input.get(f"Channel {n}", "").strip()
            }
            main = (self._pending or {}).get(CONF_MAIN_CHANNEL, "none")
            updates: dict[str, Any] = {CONF_ENABLED_CHANNELS: queue, CONF_CHANNEL_NAMES: names}
            options = self._save_monitor(**updates)
            monitor_options = options[CONF_MONITORS][str(self._serial)]
            if main in (None, "", "none"):
                monitor_options.pop(CONF_MAIN_CHANNEL, None)
            else:
                monitor_options[CONF_MAIN_CHANNEL] = int(main)
            return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="channel_names",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        f"Channel {n}",
                        default=opts.get(CONF_CHANNEL_NAMES, {}).get(str(n), ""),
                    ): _text()
                    for n in queue
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    # ---- merged (240 V) channels

    async def async_step_merged_channels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pair two channels (the two legs of a 240 V circuit) into one."""
        monitor = self._monitor
        opts = self._monitor_opts()
        errors: dict[str, str] = {}
        text = format_merged(opts)
        halved_text = format_halved(opts)
        if user_input is not None:
            text = user_input.get(CONF_MERGED, "")
            halved_text = user_input.get(CONF_HALVED, "")
            try:
                merged = parse_merged(text)
                if any(n > len(monitor.channels) for item in merged for n in item["channels"]):
                    raise ValueError("invalid_merged")
                halved = parse_halved(halved_text)
                if any(n > len(monitor.channels) for n in halved):
                    raise ValueError("invalid_halved")
                if set(halved) & {n for item in merged for n in item["channels"]}:
                    raise ValueError("merged_overlap")
            except ValueError as err:
                code = str(err)
                if code == "merged_overlap":
                    errors["base"] = "overlapping_channels"
                else:
                    errors["base"] = code if code == "invalid_halved" else "invalid_merged"
            else:
                options = self._save_monitor(**{CONF_MERGED: merged, CONF_HALVED: halved})
                monitor_options = options[CONF_MONITORS][str(self._serial)]
                if not merged:
                    monitor_options.pop(CONF_MERGED, None)
                if not halved:
                    monitor_options.pop(CONF_HALVED, None)
                return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="merged_channels",
            data_schema=vol.Schema(
                {
                    vol.Optional(CONF_MERGED, default=text): _text(),
                    vol.Optional(CONF_HALVED, default=halved_text): _text(),
                }
            ),
            errors=errors,
            description_placeholders={"serial": str(self._serial)},
        )

    # ---- alerts

    async def async_step_alerts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Thresholds for the running / over-current / over-power / voltage sensors."""
        opts = self._monitor_opts()
        errors: dict[str, str] = {}
        amps_text = format_limits(opts.get(CONF_MAX_AMPS))
        watts_text = format_limits(opts.get(CONF_MAX_WATTS))
        if user_input is not None:
            amps_text = user_input.get(CONF_MAX_AMPS, "")
            watts_text = user_input.get(CONF_MAX_WATTS, "")
            try:
                max_amps = parse_limits(amps_text)
                max_watts = parse_limits(watts_text)
            except ValueError:
                errors["base"] = "invalid_limits"
            if user_input[CONF_VOLTAGE_MIN] >= user_input[CONF_VOLTAGE_MAX]:
                errors["base"] = "invalid_voltage_range"
            if not errors:
                options = self._save_monitor(
                    **{
                        CONF_RUNNING_WATTS: user_input[CONF_RUNNING_WATTS],
                        CONF_VOLTAGE_MIN: user_input[CONF_VOLTAGE_MIN],
                        CONF_VOLTAGE_MAX: user_input[CONF_VOLTAGE_MAX],
                        CONF_MAX_AMPS: max_amps,
                        CONF_MAX_WATTS: max_watts,
                    }
                )
                return self.async_create_entry(data=options)
        number = vol.All(vol.Coerce(float), vol.Range(min=0.1, max=100000))
        return self.async_show_form(
            step_id="alerts",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_RUNNING_WATTS,
                        default=opts.get(CONF_RUNNING_WATTS, DEFAULT_RUNNING_WATTS),
                    ): number,
                    vol.Required(
                        CONF_VOLTAGE_MIN, default=opts.get(CONF_VOLTAGE_MIN, DEFAULT_VOLTAGE_MIN)
                    ): number,
                    vol.Required(
                        CONF_VOLTAGE_MAX, default=opts.get(CONF_VOLTAGE_MAX, DEFAULT_VOLTAGE_MAX)
                    ): number,
                    vol.Optional(CONF_MAX_AMPS, default=amps_text): _text(),
                    vol.Optional(CONF_MAX_WATTS, default=watts_text): _text(),
                }
            ),
            errors=errors,
            description_placeholders={"serial": str(self._serial)},
        )

    # ---- rescan

    async def async_step_rescan_channels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Forget the channel selection and expose only channels that show real power."""
        if user_input is None:
            return self.async_show_form(
                step_id="rescan_channels",
                data_schema=vol.Schema({}),
                description_placeholders={"serial": str(self._serial)},
            )
        monitor = self._monitor
        options = self._save_monitor()
        monitor_options = options[CONF_MONITORS][str(self._serial)]
        monitor_options.pop(CONF_ENABLED_CHANNELS, None)
        wanted = set(exposed_channels(monitor, monitor_options))
        main = main_channel(monitor, monitor_options)
        if main is not None:
            wanted.add(main)
        registry = er.async_get(self.hass)
        prefix = f"{self.config_entry.entry_id}_{self._serial}_ch"
        for entry in er.async_entries_for_config_entry(registry, self.config_entry.entry_id):
            unique_id = entry.unique_id
            if not unique_id.startswith(prefix):
                continue
            digits = unique_id[len(prefix) :].split("_", 1)[0]
            if digits.isdigit() and int(digits) not in wanted:
                registry.async_remove(entry.entity_id)
        return self.async_create_entry(data=options)

    # ---- temperatures

    async def async_step_temperatures(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which temperature sensors become entities."""
        monitor = self._monitor
        opts = self._monitor_opts()
        if user_input is not None:
            self._queue = sorted(int(n) for n in user_input["temperatures"])
            return await self.async_step_temperature_names()
        return self.async_show_form(
            step_id="temperatures",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "temperatures", default=[str(n) for n in enabled_temps(monitor, opts)]
                    ): _dropdown([str(t.number) for t in monitor.temperatures], multiple=True)
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    async def async_step_temperature_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Name the selected temperature sensors."""
        opts = self._monitor_opts()
        queue = self._queue or []
        if user_input is not None:
            names = {
                str(n): user_input[f"Temperature {n}"].strip()
                for n in queue
                if user_input.get(f"Temperature {n}", "").strip()
            }
            return self.async_create_entry(
                data=self._save_monitor(**{CONF_ENABLED_TEMPS: queue, CONF_TEMP_NAMES: names})
            )
        return self.async_show_form(
            step_id="temperature_names",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        f"Temperature {n}",
                        default=opts.get(CONF_TEMP_NAMES, {}).get(str(n), ""),
                    ): _text()
                    for n in queue
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    # ---- pulse counters

    async def async_step_pulses(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which pulse counters become entities."""
        monitor = self._monitor
        opts = self._monitor_opts()
        if user_input is not None:
            self._queue = sorted(int(n) for n in user_input["pulses"])
            self._pending = {CONF_ENABLED_PULSE: list(self._queue), CONF_PULSE: dict(opts.get(CONF_PULSE, {}))}
            if not self._queue:
                return self.async_create_entry(data=self._save_monitor(**self._pending))
            return await self.async_step_pulse()
        return self.async_show_form(
            step_id="pulses",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "pulses", default=[str(n) for n in enabled_pulses(monitor, opts)]
                    ): _dropdown([str(n) for n in range(1, NUM_PULSE_COUNTERS + 1)], multiple=True)
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    async def async_step_pulse(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure one pulse counter, then move to the next selected one."""
        assert self._queue and self._pending is not None
        number = self._queue[0]
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input[CONF_PULSE_PER_PULSE] <= 0:
                errors[CONF_PULSE_PER_PULSE] = "invalid_per_pulse"
            else:
                self._pending[CONF_PULSE][str(number)] = {
                    CONF_PULSE_NAME: user_input[CONF_PULSE_NAME].strip(),
                    CONF_PULSE_UNIT: user_input[CONF_PULSE_UNIT].strip(),
                    CONF_PULSE_PER_PULSE: user_input[CONF_PULSE_PER_PULSE],
                    CONF_PULSE_TIME_UNIT: user_input[CONF_PULSE_TIME_UNIT],
                    CONF_PULSE_DEVICE_CLASS: user_input[CONF_PULSE_DEVICE_CLASS],
                }
                self._queue = self._queue[1:]
                if not self._queue:
                    return self.async_create_entry(data=self._save_monitor(**self._pending))
                number = self._queue[0]
        conf = pulse_options(number, {CONF_PULSE: self._pending[CONF_PULSE]})
        return self.async_show_form(
            step_id="pulse",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PULSE_NAME, default=conf[CONF_PULSE_NAME]): _text(),
                    vol.Required(CONF_PULSE_UNIT, default=conf[CONF_PULSE_UNIT]): _text(),
                    vol.Required(
                        CONF_PULSE_PER_PULSE, default=conf[CONF_PULSE_PER_PULSE]
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0.000001, max=1000000, step="any", mode=selector.NumberSelectorMode.BOX
                        )
                    ),
                    vol.Required(CONF_PULSE_TIME_UNIT, default=conf[CONF_PULSE_TIME_UNIT]): _dropdown(
                        list(TIME_UNITS)
                    ),
                    vol.Required(
                        CONF_PULSE_DEVICE_CLASS, default=conf[CONF_PULSE_DEVICE_CLASS]
                    ): _dropdown(["none", "water", "gas"], key="pulse_device_class"),
                }
            ),
            description_placeholders={"serial": str(self._serial), "number": str(number)},
            errors=errors,
        )

    # ---- DashBox: where to send commands

    async def async_step_control_host(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Address of the GEM behind a DashBox, used for commands."""
        assert self._serial is not None
        errors: dict[str, str] = {}
        current = self._monitor_opts().get(CONF_CONTROL_HOST, "")
        if user_input is not None:
            host = user_input.get(CONF_CONTROL_HOST, "").strip()
            if not host:
                options = self._options()
                options[CONF_MONITORS].setdefault(str(self._serial), {}).pop(CONF_CONTROL_HOST, None)
                return self.async_create_entry(data=options)
            try:
                serial = await _check_device(host, DEFAULT_DEVICE_PORT, DEVICE_TYPE_GEM)
            except _CONNECT_ERRORS:
                errors["base"] = "cannot_connect"
            except Exception:
                errors["base"] = "cannot_communicate"
            else:
                if serial is not None and int(serial) != self._serial:
                    errors["base"] = "wrong_device"
                else:
                    return self.async_create_entry(data=self._save_monitor(**{CONF_CONTROL_HOST: host}))
            current = host
        return self.async_show_form(
            step_id="control_host",
            data_schema=vol.Schema({vol.Optional(CONF_CONTROL_HOST, default=current): _text()}),
            description_placeholders={"serial": str(self._serial)},
            errors=errors,
        )

    # ---- CT settings

    async def async_step_ct_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a channel whose CT type / range to edit."""
        monitor = self._monitor
        if user_input is not None:
            self._channel = int(user_input["channel"])
            return await self.async_step_ct_values()
        return self.async_show_form(
            step_id="ct_settings",
            data_schema=vol.Schema(
                {
                    vol.Required("channel"): _dropdown(
                        [str(n) for n in range(1, monitor.num_channels + 1)]
                    )
                }
            ),
            description_placeholders={"serial": str(self._serial)},
        )

    async def async_step_ct_values(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the raw CT type and range and send them to the GEM."""
        hub = self._hub
        assert hub is not None and self._channel is not None
        monitor = self._monitor
        channel = monitor.channels[self._channel - 1]
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await hub.async_call_api(monitor, api.set_ct_type, self._channel, user_input["ct_type"])
                await hub.async_call_api(monitor, api.set_ct_range, self._channel, user_input["ct_range"])
                await hub.async_refresh_settings(monitor)
            except Exception as err:
                _LOGGER.warning("Could not update CT settings: %s", err)
                errors["base"] = "command_failed"
            else:
                return self.async_create_entry(data=self._options())
        return self.async_show_form(
            step_id="ct_values",
            data_schema=vol.Schema(
                {
                    vol.Required("ct_type", default=channel.ct_type or 0): vol.All(
                        vol.Coerce(int), vol.Range(min=0, max=255)
                    ),
                    vol.Required("ct_range", default=channel.ct_range or 0): vol.All(
                        vol.Coerce(int), vol.Range(min=0, max=15)
                    ),
                }
            ),
            description_placeholders={
                "serial": str(self._serial),
                "channel": str(self._channel),
            },
            errors=errors,
        )

    # ---- packet destination

    async def async_step_packet_destination(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Point a GEM at this Home Assistant (for listen mode)."""
        hub = self._hub
        assert hub is not None
        errors: dict[str, str] = {}
        gem_host = hub.host if hub.device_type == DEVICE_TYPE_GEM else ""
        dest_port = (
            hub.port if hub.mode == MODE_LISTEN else DEFAULT_LISTEN_PORT
        )
        try:
            dest_host = await async_get_source_ip(self.hass, target_ip=gem_host or hub.host)
        except Exception:
            dest_host = ""
        if user_input is not None:
            gem_host = user_input["gem_host"].strip()
            dest_host = user_input["dest_host"].strip()
            dest_port = user_input["dest_port"]
            try:
                await api.set_packet_destination(
                    async_get_clientsession(self.hass), gem_host, dest_host, dest_port
                )
            except (TimeoutError, ClientError, OSError):
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(data=self._options())
        return self.async_show_form(
            step_id="packet_destination",
            data_schema=vol.Schema(
                {
                    vol.Required("gem_host", default=gem_host): _text(),
                    vol.Required("dest_host", default=dest_host): _text(),
                    vol.Required("dest_port", default=dest_port): _PORT,
                }
            ),
            errors=errors,
        )
