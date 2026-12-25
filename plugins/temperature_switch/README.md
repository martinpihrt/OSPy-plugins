Temperature Switch Readme
====

Tested in Python 3+

The plug-in includes a `plugin.json` manifest and reports its worker, enabled
regulation channels, temperature-source availability, configured probes, valid
readings, active runs and errors through the OSPy system health interface.

This plugin needs enabled and corect setup  the "Air Temperature and Humidity Monitor".
This plugin allows regulation from DS18B20 sensors connected to the external hardware board via an I2C bus (address 0x03). 
Visit [Martin Pihrt's blog](https://pihrt.com/clanky/moje-raspberry-pi-plugin-ospy-mereni-teploty-pomoci-ds18b20). for more information for HW.

Plugin setup
-----------

* Check Enable Control A (B, C):  
  If checked Enable Control A (B, C) control for regulation A (B, C) is enabled.

* Probe input for ON: 
  Select input temperature probe for measuring.

* Temperature for output ON:  
  Temperature value for output xx switched to on.

* Maximum run time in activate:  
  Maximum duration when activating the output (in minutes and seconds). After this time, the output will turn off regardless of other events (conditions).  

* Probe input for OFF:  
  Select input temperature probe for measuring.

* Temperature for output OFF:  
  Temperature value for output xx switched to off.

* Select Output:  
  Select output for contol.

* Status:  
  Status window from the plugin.

Visit [Martin Pihrt's blog](https://pihrt.com/clanky/moje-raspberry-pi-plugin-ospy-mereni-teploty-pomoci-ds18b20). for more information HW board with DS18B20 probe.

## MCP read access

Activate this plugin together with MCP Server to expose `temperature_switch__status` with the `read` permission and empty arguments `{}`. All cached DS probe temperatures in Celsius, source availability and last read/error timestamps. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
