# Brultech GreenEye Monitor (GEM) / DashBox for Home Assistant

Custom integration (`brultech_gem`) for Home Assistant 2026.x. It reads GreenEye Monitors
(GEM) directly or through a DashBox, works across VLANs, and can change GEM settings from
Home Assistant.

It replaces the `greeneye_monitor` integration / `hacs-greeneye-monitor`. That one fails on
current Home Assistant with
`AttributeError: property 'config_entry' of 'GreeneyeMonitorOptionsFlow' object has no setter`
because its options flow assigns `self.config_entry`, which is read-only now. This
integration never assigns it and uses `OptionsFlowWithReload`.

## Install

1. HACS > Custom repositories > add this repository as type *Integration*, or copy
   `custom_components/brultech_gem` into your Home Assistant `config/custom_components`.
2. Restart Home Assistant.
3. Remove the old `greeneye_monitor` integration/entries first (same GEM cannot be used by
   two clients at once, see *Notes*).
4. Settings > Devices & services > Add integration > *Brultech GreenEye Monitor (GEM) / DashBox*.

## Connection modes

Pick one per device. Packet format: any BIN48 or BIN32 format (BIN48-NET-TIME recommended).
ECM-1240/1220 are not supported.

| Mode | Who opens the TCP connection | Firewall rule you need |
|------|------------------------------|------------------------|
| **Connect** | Home Assistant -> device | HA VLAN -> device VLAN, TCP 8000 (GEM) or the DashBox port |
| **Listen** | device -> Home Assistant | device VLAN -> HA VLAN, TCP to the chosen listen port (default 8001) |

Example for the layout this was built for (GEM `10.230.0.110`, DashBox `10.230.0.128` on VLAN 230,
Home Assistant `192.168.230.99` on VLAN 1):

* **Connect, GEM**: allow `192.168.230.99` -> `10.230.0.110:8000`. Add the integration as
  *GEM / Connect*, host `10.230.0.110`, port `8000`. Home Assistant reconnects automatically and
  asks the GEM for a packet when it has been silent.
* **Listen, GEM**: allow `10.230.0.110` -> `192.168.230.99:8001`. Add as *GEM / Listen*, host
  `10.230.0.110` (only this source address is accepted), port `8001`. Then use
  *Configure > Point a GEM at this Home Assistant* (needs the GEM reachable on TCP 8000 once) or
  set the destination in the GEM web page to `192.168.230.99` port `8001`.
* **DashBox**: in the DashBox's *Packet Forward* settings either let Home Assistant connect (connect
  mode) or forward to `192.168.230.99:<listen port>` (listen mode). Several GEMs behind one DashBox
  appear as separate devices.

Several listen-mode entries can share the same port; each is matched by its source address.

## Entities

Per GEM device: voltage, pulse counter totals and rates, temperature probes and, per channel with
real activity:

| Sensor | Default | Notes |
| --- | --- | --- |
| Power | on | from energy differences between packets |
| Energy | on | net energy (consumed minus produced) |
| Energy consumed | on | `total_increasing`, use it in the Energy dashboard |
| Energy produced | on | only on net-metering channels (needs readable GEM settings) |
| Current | on | amps measured by the GEM |
| Apparent power | off | current x line voltage (VA) |
| Power factor | off | real / apparent power, in % |
| Leg imbalance | off | merged 240 V pairs only: difference between the two leg currents |

Optional entities (marked off above, plus *Packets received*, *Measured packet interval* and the
CT type / range numbers) can be turned on all at once with *General > Enable optional sensors*.

Diagnostic entities per GEM: *Last packet* (timestamp, stays available while the GEM is silent),
*Online* (off when the GEM stops sending), *Rejected readings* (counter values held back as
implausible), *Voltage out of range*, and per hub the *Connection* sensor.

Binary sensors per channel or merged pair: *running* (power above a threshold, off by default
unless optional sensors are enabled), plus *over current* and *over power* once you give that
channel a limit (see *Alerts*).

The link itself has a diagnostic *Connection* sensor. Unused CT inputs report junk counters but
never power, so a channel is only created once it has shown real power. Use *Configure a GEM >
Re-scan channels* to go back to that automatic selection (it also removes entities of channels
that do not qualify) or pick channels yourself under *Channels*.

Energy is net energy (consumed minus produced) in kWh; power is calculated from the difference between
packets, so it appears after the second packet. Entities become unavailable when no packet arrives
for 5 packet intervals (at least 90 s).

### Protection against corrupted counters

A single corrupted counter value makes the Energy dashboard see a meter reset and add the whole
counter (hundreds of MWh). A counter step that no circuit could produce (more than 1 MW sustained)
or an unexplained backwards jump is therefore held back, counted in *Rejected readings*, and only
accepted as a new baseline after three consecutive packets agree. Net-metering and CT settings read
from the GEM are remembered across restarts, so energy values do not shift between start-up and
the first successful settings read.

### Alerts

*Configure a GEM > Alerts* sets the running threshold (W), the normal voltage range and per-channel
limits written as `channel=value`, for example `3=20, 5=32` for over-current (A) or over-power (W).
For a merged pair use its first channel number.

## 240 V circuits (merged channels)

A 240 V load (dryer, range, heat pump) is measured with one CT on each leg, i.e. two channels.
Under *Configure a GEM > Merge channels for 240 V circuits* list the pairs, for example
`1+2=Dryer, 3+4=Oven`. Each pair becomes one set of sensors:

* power, energy, consumed / produced energy and apparent power are the **sum** of both legs
* current is the **average** of both legs (the same current flows through both)
* power factor is computed from the summed power and apparent power
* *leg 1* / *leg 2* current (and, disabled by default, power) sensors show each CT separately,
  which helps to spot a CT that is missing or clamped the wrong way

The two channels are no longer created as separate sensors. A channel can be part of one pair
only. If your GEM measures a leg against its own voltage reference this is still correct, because
the GEM computes each leg's energy itself.

### Both legs on one channel (halved current)

If both legs of a 240 V circuit run through a *single* channel (two CTs summed on one input, or
both conductors through one CT), power and energy are already correct — the GEM sees twice the
current at half the voltage — but the reported current is twice the real circuit current. List
those channel numbers under *Configure a GEM > Merge channels for 240 V circuits* in the
*Channels with both legs (current halved)* field, for example `3, 5`. The current (and the
over-current alert) then uses the halved value; apparent power and power factor stay correct.
A channel cannot be both halved and part of a merged pair.

## Whole-house channel

Choose a *Whole-house channel* in *Configure a GEM > Channels and whole-house channel* to get
*Unmetered power* and *Unmetered energy* sensors: the whole-house reading minus every other
metered circuit (merged pairs count once). The energy sensor accumulates from the moment it is
created and keeps its value across restarts, so it never decreases (it starts at 0). Negative
differences (mismatched CTs) are clamped to zero.

## Control (read + write)

When commands can reach the GEM:

* number *Packet send interval*, select *Packet format*
* numbers *CT type* and *CT range* for every exposed channel (disabled by default, raw GEM values:
  type 0-255, range 0-15)
* buttons *Synchronize clock*, *Read settings*, *Reset all counters*, *Reset pulse counters*
  (the two resets are disabled by default)
* options > *CT type and range* sets the same values from the options dialog
* options > *Point a GEM at this Home Assistant* changes the GEM packet destination

**DashBox**: it forwards packets but does not accept API commands. To control a GEM behind a
DashBox, open *Configure > Configure a GEM > Address used to send commands* and enter the GEM's own
IP (for example `10.230.0.110`, TCP 8000, reachable from Home Assistant). The serial number is
verified before it is saved.

## Options

* *General*: poll interval, temperature unit (auto / C / F), ignored GEM serial numbers, optional
  sensors on/off, reconnect delays (connect mode) and extra allowed source networks (listen mode,
  for example `10.230.0.0/24`, so a device with a changing address is still accepted).
* *Configure a GEM*: choose channels and names, a whole-house channel, 240 V pairs, re-scan,
  alerts, pulse counters (name, unit, units per pulse, rate time unit, water/gas device class) and
  temperature probes.

## Blueprint

`blueprints/automation/brultech_gem/gem_offline.yaml` notifies you when a GEM stops sending packets
and when it is back. Copy it to `config/blueprints/automation/brultech_gem/`, or import it from
its raw GitHub URL under *Settings > Automations > Blueprints*.

## Cost, billing and solar

Use Home Assistant's own tools on the *Energy consumed* sensors: the Energy dashboard for cost
(grid, solar, individual devices), and `utility_meter` helpers for daily / monthly / billing-cycle
totals. For solar, mark the net-metering channel's *Energy produced* sensor as solar production.

## Diagnostics and repairs

*Download diagnostics* on the integration page gives the redacted configuration, per channel counters
and the last raw packet of every GEM; attach it to bug reports. Repair issues are raised when a
DashBox GEM has no command address and when a GEM's settings cannot be read.

## Troubleshooting

* Many channels with absurd values or no settings: the GEM behind a DashBox cannot be queried.
  Set *Address used to send commands* and use *Re-scan channels*.
* Energy counters start at the value stored in the GEM; reset them with the *Reset all counters*
  button if they were never reset.

## Notes

* A GEM's network module usually accepts only one TCP client. Do not run Home Assistant and another
  client (old integration, GEM Monitor Pro, etc.) against the same GEM in connect mode; use listen
  mode or a DashBox if you need to share.
* If a GEM is reachable through several entries, add its serial to *Ignored GEM serial numbers* in
  all but one.
* Changing CT type/range only sends the commands to the GEM; calibrate carefully.

## Development

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python -m pip install homeassistant==2026.11.3 pytest pytest-asyncio voluptuous-serialize ruff pre-commit
.\.venv\Scripts\pre-commit install
.\.venv\Scripts\python -m pytest
.\.venv\Scripts\ruff check custom_components tests
```

Linting uses [ruff](https://docs.astral.sh/ruff/) (configured in `ruff.toml`) and runs in CI and as
a pre-commit hook together with JSON/YAML checks.

The tests run the hub against a fake GEM over real TCP sockets and check every config/options form
and entity platform with a minimal Home Assistant stand-in. It has not been tested against real
hardware.
