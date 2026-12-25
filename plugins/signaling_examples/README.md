Signaling Examples Readme
====

Tested in Python 3+

This is Example signal plugin provides functions triggered by signals from core program.  
Example signals from: webpages.py, scheduler.py, stations.py, plugins:  

The plug-in includes an OSPy `plugin.json` manifest and implements `health()`.
Signal receivers are registered directly during plug-in startup and fully
disconnected during shutdown; no background thread is required. Diagnostics
reports the registered receiver count and last received signal.

* signal('loggedin')<br>
* signal('value_change')<br>
* signal('option_change')<br>
* signal('rebooted')<br>
* signal('restarted')<br>
* signal('station_names')<br>
* signal('program_change')<br>
* signal('program_deleted')<br>
* signal('program_toggled')<br>
* signal('program_runnow')<br>
* signal('zone_change')<br>
* signal('rain_active')<br>
* signal('rain_not_active')<br>
* signal('master_one_on')<br>
* signal('master_one_off')<br>
* signal('master_two_on')<br>
* signal('master_two_off')<br>
* signal('pressurizer_master_relay_on')<br>
* signal('pressurizer_master_relay_off')<br>
* signal('poweroff')<br>
* signal('ospyupdate')<br>
* signal('station_on')<br>
* signal('station_off')<br>
* signal('station_clear')<br>
* signal('internet_available')<br>
* signal('internet_not_available')<br>
* signal('rain_delay_set')<br>
* signal('rain_delay_remove')<br>
* signal('hass_plugin_update')<br>
* signal('core_30_sec_tick')<br>
* signal('air_temp_humi_plugin_update')<br>

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
