Thermostat Readme
====

Tested in Python 3+

The plug-in includes a `plugin.json` manifest and reports its worker, enabled thermostats, current temperatures, unavailable sources or setup errors, active program actions, latest cycle and errors through the OSPy system health interface.

The thermostat plugin checks selected temperature sources and starts or stops selected OSPy programs when the configured temperature limits are reached.

Temperature input is fail-closed. If a configured source does not provide a valid current temperature, the plug-in marks that thermostat unavailable and stops its selected program. For Shelly Cloud sources, cached temperature values from a device reported as offline are rejected.

Optionally require a heating-water temperature before any thermostat program can run. Select its source and channel, then set the minimum temperature. When this condition is enabled, all thermostat programs run only while the measured water temperature is above the minimum; the plugin stops them if the temperature is below the minimum or unavailable. The enabled state, source, channel, Shelly temperature value and minimum temperature persist across an OSPy restart.

Up to 20 thermostats can be created, edited and deleted as independent cards. Existing settings from the earlier three-slot version are retained automatically.

Each thermostat has a low temperature, a high temperature and one selected program. The low and high limits create hysteresis. For example, low 22.4 C and high 22.6 C means that no action is repeated while the temperature stays between these values.

Each enabled thermostat must use a different OSPy program. This prevents one thermostat from stopping a program controlled by another thermostat.

Temperature sources
-----------
* Air Temperature DS probes
* OSPy sensors
* Shelly Cloud temperature values

Plugin setup
-----------
* Use thermostat:
  Enable or disable the whole plugin. Disabling the plugin stops programs assigned to enabled thermostats.

* Show in footer:
  Show a short thermostat status in the OSPy home page footer.

* Check interval:
  How often the temperatures are checked. Operating time boundaries are handled independently of this interval.

* Require heating-water temperature:
  Turn on the main boiler-running condition. Select the source, channel, and, for Shelly, the measured temperature value. Thermostat programs run only while this temperature is above the configured minimum. The condition is disabled by default to preserve existing installations; once enabled, an unavailable or low temperature stops every thermostat program.

* Add thermostat / Save thermostat / Delete:
  Create, edit or delete thermostat cards. Deleting an enabled thermostat stops its selected program.

* Thermostat enabled:
  Enable or disable one thermostat. Disabling an active thermostat stops its selected program.

* Temperature source:
  Select where the temperature is read from.

* Channel:
  Select a DS probe, OSPy sensor or Shelly device.

* Shelly temperature:
  Select which Shelly temperature value is used. This option is shown only for the Shelly Cloud source and is useful for Shelly devices with more temperature probes. For example, Temperature 3 means the third temperature value reported by the selected Shelly device. An offline Shelly device is treated as unavailable even if the integration still contains its last temperature. DS probes and OSPy sensors do not use this option.

* Program:
  Select the OSPy program controlled by this thermostat. One program can be assigned to only one enabled thermostat.

* Low temperature / Low action:
  When the temperature is equal or lower than the low value, the selected low action is executed once.

* High temperature / High action:
  When the temperature is equal or higher than the high value, the selected high action is executed once.

* Limit operating time:
  Leave disabled for continuous operation. Enable it to run the thermostat only from the selected start time up to, but not including, the selected end time. Overnight windows such as 22:00 to 06:00 are supported. The selected program is stopped when the operating window ends.

Note
-----------
The plugin controls OSPy programs only. If you need to control a relay by URL, use an OSPy program together with the CLI Control plugin.

## MCP read access

Activate this plugin together with MCP Server to expose `thermostat__status` with the `read` permission and empty arguments `{}`. All zone temperatures and states, program mapping and heating-water temperature/condition. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
