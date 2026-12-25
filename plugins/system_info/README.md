System Information Readme
====

Tested in Python 3+

This plugin prints all available system information.  

The plug-in includes an OSPy `plugin.json` manifest and implements `health()`.
Diagnostics reports whether the optional I2C, `lsusb`, and process-list data
sources are available. Missing optional sources do not prevent the main system
information page from opening.

## MCP read access

Activate this plugin together with MCP Server to expose `system_info__status` with the `read` permission and empty arguments `{}`. System name, release, machine architecture and Python version; no I2C scan or OS commands. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
