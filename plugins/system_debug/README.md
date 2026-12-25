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

## MCP read access

Activate this plugin together with MCP Server to expose `system_debug__status` with the `read` permission and empty arguments `{}`. Technical-debug logging enabled flag; no log-file contents. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
