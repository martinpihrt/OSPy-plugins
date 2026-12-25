Door Opening Readme
====

Tested in Python 3+

This plugin allows to activate for a certain time a given output (station) to which an electromagnetic lock is connected, or an input for controlling the door gate travel). 

Plugin setup
-----------
* Select Output:
  Select the station name (or output) for opening door.  

* Time to open:
  The maximum time to activate the selected output.

* Status:
  Status window of the plugin.

* Open Door button:
  Start opening door for the selected station and time.

The plug-in includes an OSPy `plugin.json` manifest, registers its one-shot
activation worker with the shared plug-in runtime, and implements `health()`.
Diagnostics reports the selected output, configured opening time, worker state,
and whether a Door Opening run is active.

## MCP read access

Activate this plugin together with MCP Server to expose `door_opening__status` with the `read` permission and empty arguments `{}`. Selected output, opening duration and whether an opening is currently in progress. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
