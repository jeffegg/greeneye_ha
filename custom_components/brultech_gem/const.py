"""Constants for the Brultech GreenEye Monitor (GEM) / DashBox integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "brultech_gem"

# Config entry data
CONF_DEVICE_TYPE: Final = "device_type"
CONF_CONNECTION_MODE: Final = "connection_mode"
CONF_CONTROL_PORT: Final = "control_port"
CONF_SERIAL: Final = "serial"

DEVICE_TYPE_GEM: Final = "gem"
DEVICE_TYPE_DASHBOX: Final = "dashbox"

# "connect": Home Assistant opens the TCP connection to the device.
#            Only needs a firewall rule  HA VLAN -> device VLAN.
# "listen":  The device pushes to a TCP port on Home Assistant.
#            Needs a firewall rule  device VLAN -> HA VLAN.
MODE_CONNECT: Final = "connect"
MODE_LISTEN: Final = "listen"

DEFAULT_DEVICE_PORT: Final = 8000  # GEM TCP/HTTP port
DEFAULT_LISTEN_PORT: Final = 8001
DEFAULT_POLL_INTERVAL: Final = 30  # seconds of silence before asking for a packet

# Config entry options
CONF_POLL_INTERVAL: Final = "poll_interval"
CONF_TEMPERATURE_UNIT: Final = "temperature_unit"
CONF_IGNORED_SERIALS: Final = "ignored_serials"
CONF_MONITORS: Final = "monitors"
CONF_EXTRA_SENSORS: Final = "extra_sensors"  # enable the optional sensors by default
CONF_ALLOWED_NETWORKS: Final = "allowed_networks"  # listen mode: extra source CIDRs
CONF_RECONNECT_MIN: Final = "reconnect_min"
CONF_RECONNECT_MAX: Final = "reconnect_max"

# Per-monitor options (stored under options["monitors"][str(serial)])
CONF_ENABLED_CHANNELS: Final = "enabled_channels"
CONF_CHANNEL_NAMES: Final = "channel_names"
CONF_ENABLED_PULSE: Final = "enabled_pulse"
CONF_PULSE: Final = "pulse"
CONF_ENABLED_TEMPS: Final = "enabled_temps"
CONF_TEMP_NAMES: Final = "temp_names"
CONF_CONTROL_HOST: Final = "control_host"
CONF_MERGED: Final = "merged_channels"  # [{"channels": [a, b], "name": "..."}]
CONF_HALVED: Final = "halved_channels"  # [3]: both 240 V legs on one channel, current halved
CONF_MAIN_CHANNEL: Final = "main_channel"  # whole-house channel number
CONF_RUNNING_WATTS: Final = "running_watts"  # "running" binary sensors turn on above this
CONF_MAX_AMPS: Final = "max_amps"  # {"3": 20.0}: over-current limit per channel
CONF_MAX_WATTS: Final = "max_watts"  # {"3": 3000.0}: over-power limit per channel
CONF_VOLTAGE_MIN: Final = "voltage_min"
CONF_VOLTAGE_MAX: Final = "voltage_max"

DEFAULT_RUNNING_WATTS: Final = 15.0
DEFAULT_VOLTAGE_MIN: Final = 108.0
DEFAULT_VOLTAGE_MAX: Final = 132.0

# Pulse counter options
CONF_PULSE_NAME: Final = "name"
CONF_PULSE_UNIT: Final = "unit"
CONF_PULSE_PER_PULSE: Final = "per_pulse"
CONF_PULSE_TIME_UNIT: Final = "time_unit"
CONF_PULSE_DEVICE_CLASS: Final = "device_class"

TIME_UNITS: Final = ("s", "min", "h")
TIME_UNIT_SECONDS: Final = {"s": 1, "min": 60, "h": 3600}

NUM_PULSE_COUNTERS: Final = 4
NUM_TEMPERATURE_SENSORS: Final = 8

# Timing
CONNECT_TIMEOUT: Final = 10
RECONNECT_MIN: Final = 5
RECONNECT_MAX: Final = 120
API_TIMEOUT: Final = timedelta(seconds=10)
STALE_MIN_SECONDS: Final = 90
STALE_INTERVAL_FACTOR: Final = 5
STALE_CHECK_INTERVAL: Final = timedelta(seconds=30)
# A connection that delivers nothing for this long is torn down.
CONNECTION_IDLE_TIMEOUT: Final = 300

# GEM HTTP "setup" port used to change the packet destination
GEM_HTTP_PORT: Final = 8000
