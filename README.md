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

Per GEM device: voltage, power / energy / (disabled by default) current per active channel, pulse
counter totals and rates, temperature probes. The link itself has a diagnostic *Connection* sensor.
Channels that never recorded anything are not created until you choose them in the options.

Energy is net energy (consumed minus produced) in kWh; power is calculated from the difference between
packets, so it appears after the second packet. Entities become unavailable when no packet arrives
for 5 packet intervals (at least 90 s).

## Control (read + write)

When commands can reach the GEM:

* number *Packet send interval*, select *Packet format*
* buttons *Synchronize clock*, *Read settings*, *Reset all counters*, *Reset pulse counters*
  (the two resets are disabled by default)
* options > *CT type and range* sets raw CT type (0-255) and range (0-15) per channel
* options > *Point a GEM at this Home Assistant* changes the GEM packet destination

**DashBox**: it forwards packets but does not accept API commands. To control a GEM behind a
DashBox, open *Configure > Configure a GEM > Address used to send commands* and enter the GEM's own
IP (for example `10.230.0.110`, TCP 8000, reachable from Home Assistant). The serial number is
verified before it is saved.

## Options

* *General*: poll interval, temperature unit (auto / C / F), ignored GEM serial numbers.
* *Configure a GEM*: choose channels and names, pulse counters (name, unit, units per pulse,
  rate time unit, water/gas device class) and temperature probes.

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
.\.venv\Scripts\python -m pip install homeassistant==2026.11.3 pytest pytest-asyncio voluptuous-serialize
.\.venv\Scripts\python -m pytest
```

The tests run the hub against a fake GEM over real TCP sockets and check every config/options form
and entity platform with a minimal Home Assistant stand-in. It has not been tested against real
hardware.
