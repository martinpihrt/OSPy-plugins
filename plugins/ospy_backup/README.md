OSPy Backup Readme
====

Tested in Python 3+

Version 1.0.5 implements `ospy.provider.v1`, declares an explicit Automation Rules action and exposes guarded mobile create/download controls for the newest plug-in data ZIP. Mobile metrics use stable IDs and declare `last_backup_size` as `quantity=data_size` with unit `B`, allowing clients to format the byte count for display. Concurrent requests remain rejected and the resulting file name and size are returned to action history.

The mobile manifest declares action ID `create_backup` with an empty JSON payload and download ID `latest_backup`. After a successful creation, the mobile card advertises the available ZIP; `mobile_download('latest_backup')` returns only its verified path, base file name and `application/zip` MIME type for streaming by the matching OSPy Mobile API endpoint. This is a plug-in-data archive and is separate from complete OSPy system backups.

This extension creates a backup of data directories from all available installed extensions in OSPy. Example: "Air Temperature and Humidity Monitor/data". Local records from plugins (for example json files with temperature, etc...) are most often found in the plugins data directories. Backups can be downloaded to our computer (phone) and possibly uploaded back to data directories in specific plugins after unpacking. Backups are in zip format (example: 20240417-201606-PluginsBackup.zip. If possible, store all records from the plugins on to your own database storage (MySQL) instead of in local "data" directories. Not only does this save the Raspberry Pi SD card, but in the event of an OSPy crash, we won't lose the saved data (since it's outside of OSPy in the database). To connect to the database, we can use an extension called: database_connector. Which will ensure the storage of data from our plugins.

The plug-in includes an OSPy `plugin.json` manifest and implements the common lifecycle and `health()` interfaces. Its former one-shot worker was removed because backups are created synchronously on request. Concurrent backup requests are rejected, and a stop request is checked between copied plug-in data directories. Diagnostics reports an active backup, the latest successful archive name and size, and the latest failure or cancellation. The latest successful archive is discovered from the plug-in data directory, so its status remains available after OSPy or the plug-in is restarted.

## MCP read access

Activate this plugin together with MCP Server to expose `ospy_backup__status` with the `read` permission and empty arguments `{}`. Backup-running state, last successful backup size and timestamp, and last failure timestamp; no archive contents or paths. Reading uses cached state, does not initiate device/network requests or actions, and never exports credentials. Unavailable or stale measurements are identified explicitly.
