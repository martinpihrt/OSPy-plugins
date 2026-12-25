CLI Control Readme
====

Tested in Python 3+

This plugin can be used to control devices such as remote RF units via Linux commands.
Enter command line commands to be issued when a station is to be started or stopped.
For example a command might look like: wget http://xxx.xxx.xxx.xxx/relay1on
Leave fields blank for any stations not to be controlled from the command line.

The plug-in includes an OSPy `plugin.json` manifest and implements `health()`.
Station signal receivers are registered directly during startup and disconnected
during shutdown; no background thread is required. Diagnostics reports whether
control is enabled, receiver registration, configured command count, and the
latest command result.

Plugin setup
-----------

* Check Use CLI Control:  
  If checked enabled plugin is enabled. 

* Check Enable logging:  
  If checked enabled logging is enabled.   

* Station:  
  Station number (Number from set outputs in options.)
  
* Start Command:  
  Start Command for all stations.

* Stop Command:  
  Stop Command for all stations.

* Status:  
  Status window from the plugin.

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
