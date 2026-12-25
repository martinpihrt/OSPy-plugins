Button Control Readme
====

Tested in Python 3+

This plugin uses a circuit board with MCP23017 controller connected to the OSPy Sprinkler board via the I2C interface.  
This plug-in includes eight buttons with optional functions and signalisating via eicht LEDs.  
Visit <a href="https://pihrt.com/clanky/moje-raspberry-pi-plugin-ospy-8-tlacitek-8-led">Martin Pihrt's blog</a> for more information.
I2C address for MCP23017: 0x20 to 0x27.  

The plug-in includes an OSPy `plugin.json` manifest, registers its polling
worker with the shared plug-in runtime, uses the common stop signal, and
implements `health()`. Diagnostics reports enablement, worker state, configured
I2C address, latest successful controller read, and the latest communication
error. I2C bus handles are closed after each operation.

Plugin setup
-----------
* Check Use Button:  
  If checked use button plugin is enabled.  

* Address for MCP23017 controller:
  Selector for I2C address in range 0x20 to 0x27.  

* First stop:  
  First stop everything running and then start the program.   
  If we want to start a new program and add it to the running ones, we will leave this option off.  

* Select:  
  Run-now program 1  
  Run-now program 2  
  Run-now program 3  
  Run-now program 4  
  Run-now program 5  
  Run-now program 6  
  Run-now program 7  
  Run-now program 8  
  Restart system (OS system)  
  Shutdown system (OS system)  
  Stop stations  
  Enable scheduler  
  Disable Scheduler  
* Status:  
  Status window from the plugin.

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
