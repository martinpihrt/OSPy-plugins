Prototype Readme
====

Tested in Python 3+

The example now includes a `plugin.json` manifest, uses the shared OSPy plug-in
runtime for its worker, and demonstrates a `health()` report with lifecycle,
counter, latest cycle and error information.

The proto plugin is designed as a starting point for creating new plugin for OSPy. It does not perform any useful action but contains the basic components necessary for a functioning plugin. More detailed information can be found directly in the plugin on the help page.

The basic structure is as follows:

    plugins
    + plugin_name
      + data
      + docs
      + static
      + templates
      + __init__.py
      + plugin.json
      \ README.md

The static files will be made accessible automatically at the following location:
/plugins/plugin_name/static/...

All *.md files in the docs directory will be visible in the help page.
The README.md (if available) will be the first entry in the help page
and might be used in the future as a description for plug-in browsing.

## MCP integration

This plugin supports read-only access through MCP Server. See the [MCP Server guide](https://github.com/martinpihrt/OSPy/blob/beta/ospy/docs/MCP_Server.md) for connection instructions and the complete command reference.
