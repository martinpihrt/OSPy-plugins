Weather Dashboard Readme
====

Tested in Python 3+

This plugin displays selected values from other OSPy plugins and OSPy sensors on one dashboard.
Each value is configured as one gauge. The dashboard can show gauges as round canvas meters or as simple text values.

The plug-in includes a manifest declaring access to OSPy sensors and other plug-in readings, uses the shared OSPy lifecycle, and reports configured gauges, refreshes and unavailable values through the Diagnostics health interface.
Its mobile API exposes the same canvas/text mode, current values, scale, ticks and colored limits used by the web dashboard so native clients can reproduce the configured presentation.

## Mobile application

Open Plug-ins and expand Weather Dashboard operating data in the OSPy mobile application. Canvas mode displays every enabled gauge as a native radial meter below the previous one and applies its configured minimum, maximum, tick labels and red, blue and green ranges. Text mode displays the same live values and units using the configured text size. The expanded panel refreshes automatically while it remains open, and pulling down on the Plug-ins page reloads the complete plug-in list.


Plugin setup
-----------
* Dashboard mode:  
  Select Canvas mode for round meters or Text mode for simple text values.

* Canvas size:  
  The number determines the size of the round meter in canvas mode.

* Text font:  
  The number determines the font size in text mode.

* Add Gauge:  
  Adds a new gauge with default settings.

* Delete:  
  Removes the selected gauge from the dashboard.

* Enabled:  
  If checked, this gauge is shown on the dashboard. If unchecked, the gauge is saved but hidden.

* Name:  
  Name displayed on the canvas meter or before the text value.

* Unit:  
  Unit displayed after the value, for example C, %, cm, l, V, or km/h.

* Source:  
  Select where the value is read from. Available sources are loaded from the plugin source registry.

* Channel:  
  Select the input channel for the selected source. The list changes automatically after changing Source.

* Value type:  
  Select which value from the selected source is displayed. The list changes automatically after changing Source.

* Ticks:  
  Comma separated scale labels for the canvas meter, for example 0,25,50,75,100.

* Min:  
  Minimum value of the canvas meter scale.

* Max:  
  Maximum value of the canvas meter scale.

* Red color from to:  
  Red color on the canvas meter scale according to the value from to.

* Blue color from to:  
  Blue color on the canvas meter scale according to the value from to.

* Green color from to:  
  Green color on the canvas meter scale according to the value from to.


Available sources
-----------
* Air Temperature:  
  Reads DS18B20 probes from the Air Temperature and Humidity Monitor plugin.

* Tank Monitor:  
  Reads percent and volume values from the Water Tank Monitor plugin.

* Current Loop:  
  Reads percent, cm, liter, and voltage values from the Current Loop Tanks Monitor plugin.

* Wind Monitor:  
  Reads wind speed from the Wind Speed Monitor plugin.

* OSPy Sensor:  
  Reads values from configured OSPy sensors.

* Shelly Cloud:
  Reads cached Shelly values without starting another network request. Shelly Pro 3EM and Shelly 3EM-63T Gen3 provide per-phase power, reverse power, voltage, current, power factor and energy together with total power and total energy.


Using the dashboard
-----------
After changing settings press Submit to save all gauges.
Open the dashboard page to view the configured values.
Values are refreshed automatically.

## MCP read access

Activate this plugin together with MCP Server to expose `weather_dashboard__status` with the `read` permission and empty arguments `{}`. Configured gauges with cached source snapshots and native OSPy sensor values. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
