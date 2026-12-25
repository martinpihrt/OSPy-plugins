Speed Monitor Readme
====

Tested in Python 3+

The plug-in includes a `plugin.json` manifest and reports its worker, active test,
latest ping, download and upload values, successful test and errors through the
OSPy system health interface.

This plugin monitors and logs the speed of the Internet connection after a certain set interval. Download and upload speed are in Mbps. The response time (ping) is given in milliseconds. This extension arose as a whip on rogue Internet service providers. Many thanks: https://github.com/sivel/speedtest-cli.


Plugin setup
-----------
* Check Use Monitor:    
  If checked speed monitor is active.  

* Interval for testing:  
  Testing interval (minimum 1 minute).

* Enable logging:  
  Enable logging and graphing.

* Maximum number of log records:  
  Maximum number of log records (only for csv file).

* Interval for logging:  
  Logging interval (minimum 1 minute).

* Select filter for graph history:   
  Without limits
  Day filter
  Month filter
  Year filter

* Show in footer:    
  Show data from plugin in footer on home page.
  
* Status:  
  Status window from the plugin.

## MCP read access

Activate this plugin together with MCP Server to expose `speed_monitor__status` with the `read` permission and empty arguments `{}`. Last cached ping in milliseconds and upload/download in Mbit/s, test-running state and sample validity; does not start a speed test. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
