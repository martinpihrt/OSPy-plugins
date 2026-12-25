System Information Readme
====

Tested in Python 3+

This plugin prints all available system information.  

The plug-in includes an OSPy `plugin.json` manifest and implements `health()`.
Diagnostics reports whether the optional I2C, `lsusb`, and process-list data
sources are available. Missing optional sources do not prevent the main system
information page from opening.

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
