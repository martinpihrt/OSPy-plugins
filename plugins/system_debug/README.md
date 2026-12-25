System Debug Information Readme
====

Tested in Python 3+

This plugin prints debug information from events log file.  
You must first enabled debug in options.  
File can be deleted by pressing "Delete file" button.  

Maximum number of records
-----------
* 2000 = maximum records wiew in status windows.


Event type
-----------
* debug message
* info message
* warning message
* error message  

For download event-log file as txt click on to txt. 

The plug-in includes an OSPy `plugin.json` manifest and implements `health()`.
Diagnostics reports whether debug logging is enabled and whether its log file
is available.

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
