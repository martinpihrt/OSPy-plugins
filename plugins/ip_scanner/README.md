IP Scanner Readme
====

Tested in Python 3+

This plugin prints all available network devices on same range as OSPy.

The scanner shows the OSPy IP address, network interface, local network range,
gateway and a table of discovered devices. Each device can include IP address,
MAC address, hostname, vendor hint, ARP state and notes such as Gateway,
This OSPy or Sensor candidate.

The optional Check common web ports setting checks ports 80, 443, 8080 and 8081
for discovered devices.

The plug-in includes an OSPy `plugin.json` manifest, registers its scanning
worker with the shared plug-in runtime, uses the common stop signal, and
implements `health()`. A stop request is propagated into queued host checks so
only the currently running, timeout-bounded commands need to finish.
Diagnostics reports worker and scan state, network interface and range, last
completed scan, device count, optional port checking, and the latest error.

## MCP read access

Activate this plugin together with MCP Server to expose `ip_scanner__status` with the `read` permission and empty arguments `{}`. Cached local network and discovered device IP/MAC/name/port inventory; does not launch a scan. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
