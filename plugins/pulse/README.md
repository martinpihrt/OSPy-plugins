Pulse Output Test Readme
====

Tested in Python 3+

This plugin sends a 1Hz signal to a selected output for a given amount of time. (To discover the location of a valve.)
After running the test, the output will be set to the last known state.

Plugin setup
-----------
* Select Output:
  Select the station name (or output) to test.  

* Time to test:
  The maximum time to activate the selected output.

* Status:
  Status window of the plugin.

* Start test button:
  Start the test for the selected station and time.

* Stop test button:
  Stop the test immediately.

The plug-in includes an OSPy `plugin.json` manifest, registers the pulse worker
with the shared plug-in runtime, responds to both the test stop control and the
common plug-in stop request, and implements `health()`. Diagnostics reports the
selected output, test duration, worker state, and current output state.

The hardware should be connected as follows:
<a href="/plugins/pulse/static/images/schematics.png"><img src="/plugins/pulse/static/images/schematics.png" width="100%"></a>

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
