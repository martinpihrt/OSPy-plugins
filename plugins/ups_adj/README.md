UPS Monitor Readme
====

Tested in Python 3+

The plug-in includes a `plugin.json` manifest and reports its worker, power-line input, automatic shutdown setting, countdown and delay, latest check and errors through the OSPy system health interface. The UPS shutdown output is returned low when the plug-in stops.

## MCP access

With MCP Server enabled, version 1.0.6 registers `ups_adj__status` with `read` permission and no parameters. It returns cached mains status (`ok`, `fault` or `unknown`), monitoring and worker state, automatic shutdown setting, countdown in seconds, configured delay in minutes, measurement validity and the age/time of the last check. Unobserved, disabled, failed or stale (older than 30 seconds) readings return `unknown` and no countdown. It neither reads GPIO directly nor changes outputs or configuration. The plug-in has no battery charge measurement. Refresh or reconnect the MCP client after updating to discover the new tool.

UPS Uninterruptible Power Supply (Source)
This plugin checked power line for system.  
If a power-line fault lasts for the configured time, the plug-in can send an E-mail and automatically shut down the system and UPS.</p>


Plugin setup
-----------
* Check Use UPS:  
  If checked use UPS plugin is enabled.  

* Check Send email with error:  
  If checked send email with error e-mail notification plugin sends e-mail with error.    
  For this function required e-mail notification plugin with all setup in plugin.  

* Automatic system shutdown:
  Enabled by default to preserve the existing plug-in behaviour. Disable it to continue monitoring, logging and sending E-mail notifications without shutting down OSPy and without sending the UPS shutdown pulse.

* Max time for shutdown countdown:  
  Type maximum certain time to shutdown system and UPS. Maximum time is 999 minutes.  

* Power line state:  
  Actual state on the Power line.

* Status:  
  Status window from the plugin.  

* Enable local logging:  
  Enable logging and graphing.

* Check Enable SQL logging:  
  If checked enabled logging save measure value to SQL database. This option requires the Database Connector extension to be installed and configured. The button will delete the upsmonitor table from the database, thus deleting all saved data from this extension! This promotion is non-refundable!   

* Graph history  
  Use quick ranges (Today, 24 h, 7 days, 30 days, All) or set a custom From/To range. The graph refreshes without reloading the settings page.     

Power line is connected via optocoupler between GPIO 23 - pin 16 and ground.
When automatic shutdown is enabled, the output pulse on GPIO 24 - pin 18 (via optocoupler open collector and ground) shuts down the UPS battery.


The hardware should be connected as follows:  
<a href="/plugins/ups_adj/static/images/schematics.png"><img src="/plugins/ups_adj/static/images/schematics.png" width="100%"></a>

Recommend using optocoupler between GPIO and UPS. Visit [Martin Pihrt's blog](https://pihrt.com/clanky/moje-rapsberry-pi-zavlazovani-zahrady). for more information.

## MCP read access

Activate this plugin together with MCP Server to expose `ups_adj__status` with the `read` permission and empty arguments `{}`. Mains state, shutdown countdown and monitoring/freshness state. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
