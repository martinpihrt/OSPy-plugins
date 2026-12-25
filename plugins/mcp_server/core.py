"""Bounded adapters to OSPy's existing models and scheduler."""
import datetime
import inspect
import platform

from .registry import ToolError, object_schema

INTEGER = {'type': 'integer', 'minimum': 0, 'maximum': 4095}
BOOLEAN = {'type': 'boolean'}
TEXT = {'type': 'string', 'minLength': 1, 'maxLength': 120}
LIMIT = {'type': 'integer', 'minimum': 1, 'maximum': 500}
SETTINGS = {
    'name': TEXT,
    'station_delay': {'type': 'number', 'minimum': 0, 'maximum': 3600},
    'max_usage': {'type': 'number', 'minimum': 0, 'maximum': 100000},
    'level_adjustment': {'type': 'number', 'minimum': 0, 'maximum': 10},
    'scheduler_enabled': BOOLEAN,
}


class Core:
    def __init__(self, maximum_seconds, plugin_version):
        from api.v1 import api
        from ospy.options import options
        from ospy.stations import stations
        from ospy.programs import programs
        from ospy.runonce import run_once
        from ospy.log import log
        self.api, self.options, self.stations = api, options, stations
        self.programs, self.run_once, self.log = programs, run_once, log
        self.maximum_seconds = maximum_seconds
        self.plugin_version = plugin_version

    def station(self, station):
        if station >= self.stations.count():
            raise ToolError('station_unavailable')
        return self.stations.get(station)

    def program(self, program):
        if program >= self.programs.count():
            raise ToolError('invalid_parameters')
        return self.programs.get(program)

    def start_station(self, station, seconds):
        from ospy.inputs import inputs
        from ospy.options import rain_blocks
        s = self.station(station)
        if 'respect_safety' not in inspect.signature(self.run_once.set).parameters:
            raise ToolError('core_upgrade_required')
        if (not s.enabled or s.is_master or s.is_master_two or s.is_master_by_program or s.active):
            raise ToolError('station_unavailable')
        if (not self.options.scheduler_enabled or self.options.manual_mode or
                (not s.ignore_rain and (rain_blocks.seconds_left() > 0 or inputs.rain_sensed()))):
            raise ToolError('safety_block')
        if not 1 <= seconds <= self.maximum_seconds():
            raise ToolError('invalid_parameters')
        now = datetime.datetime.now()
        if any(self.run_once.active_intervals(now, now + datetime.timedelta(days=1), s.index)
               for s in self.stations.get()):
            raise ToolError('run_once_busy')
        # Core schedules this request with manual=False so rain, scheduler state,
        # capacity, master timing and plugin safety shutdowns remain effective.
        self.run_once.set({station: seconds}, respect_safety=True)
        return {'status': 'queued', 'station': station, 'seconds': seconds}

    def stop_station(self, station):
        self.station(station)
        if not hasattr(self.run_once, 'cancel'):
            raise ToolError('core_upgrade_required')
        self.run_once.cancel(station)
        # Finish the native intervals so the scheduler cannot resume this run.
        for interval in self.log.active_runs():
            if interval['station'] == station:
                self.log.finish_run(interval)
        self.stations.deactivate(station)
        return {'status': 'stopped', 'station': station}

    def stop_all(self):
        from ospy import outputs
        self.options.scheduler_enabled = False
        self.programs.run_now_program = None
        self.run_once.clear()
        self.log.finish_run(None)
        self.stations.clear()
        outputs.relay_output = False
        return {'status': 'stopped', 'scheduler_enabled': False}

    def program_enabled(self, program, enabled):
        p = self.program(program)
        p.enabled = enabled
        if not enabled:
            for entry in self.log.active_runs():
                if entry.get('program') == program:
                    self.log.finish_run(entry)
                    self.stations.deactivate(entry['station'])
        return self.api._program_data(p)

    def program_update(self, program, changes):
        p = self.program(program)
        if any(e.get('program') == program for e in self.log.active_runs()):
            raise ToolError('program_busy')
        self.api._update_program(p, changes, require_schedule=False)
        # The API validates on a detached candidate and copies its fields. Save
        # explicitly after that copy, including when a schedule alone changed.
        self.options.save(p, p.index)
        return self.api._program_data(p)

    def sensors(self):
        # _sensor_snapshot only obtains the finite collection. Convert each
        # native object just like the mobile API before passing it to sanitize.
        return [self.api._sensor_data(sensor) for sensor in self.api._sensor_snapshot()]

    def settings(self):
        return {key: getattr(self.options, key) for key in SETTINGS}

    def settings_update(self, changes):
        for key, value in changes.items():
            setattr(self.options, key, value)
        return self.settings()

    def schedule(self, hours=24, limit=100):
        from ospy.scheduler import predicted_schedule
        now = datetime.datetime.now()
        entries = predicted_schedule(now, now + datetime.timedelta(hours=hours))
        return self.api._safe_value(entries[:limit])

    def logs(self, kind='runs', limit=100):
        from ospy.log import logEV
        records = self.log.finished_runs() if kind == 'runs' else logEV.finished_events()
        return self.api._safe_value(list(reversed(records))[:limit])

    def plugins(self):
        import plugins
        running = set(plugins.running())
        return [{'id': p, 'running': p in running,
                 'name': plugins.plugin_manifest(p).get('name', p),
                 'version': plugins.plugin_manifest(p).get('version', '')}
                for p in plugins.available()]

    def plugin_snapshot(self, plugin):
        import plugins
        if plugin not in plugins.running():
            raise ToolError('invalid_parameters')
        result = {'health': plugins.plugin_health(plugin),
                  'provider': None, 'provider_status': 'not_supported',
                  'read_data': None, 'read_status': 'not_registered', 'read_tools': []}
        # Health is independent of the optional provider contract. A provider
        # failure must not discard a valid health report or expose exceptions.
        if plugins.plugin_manifest(plugin).get('provider', {}).get('contract') == 'ospy.provider.v1':
            try:
                result['provider'] = plugins.plugin_provider_snapshot(plugin)
                result['provider_status'] = 'ok'
            except Exception:
                result['provider_status'] = 'error'
        # Existing clients may retain only the original core tool list. Reuse
        # the owner's explicit read registration rather than exporting module
        # attributes or requiring the unrelated provider contract.
        registry = getattr(self, '_registered_tools', None)
        if registry is not None:
            entries = [entry for entry in registry.visible(('read',))
                       if entry['owner'] == plugin]
            result['read_tools'] = [entry['name'] for entry in entries[:128]]
            status_name = plugin + '__status'
            if status_name in result['read_tools']:
                try:
                    result['read_data'] = registry.execute(
                        status_name, {}, lambda permission: permission == 'read')
                    result['read_status'] = 'ok'
                except Exception:
                    # Preserve independent health/provider reports and never
                    # return handler arguments or raw exception text.
                    result['read_status'] = 'error'
        return result

    def system(self):
        from ospy import version
        return {'ospy': version.ver_str, 'plugin': self.plugin_version, 'python': platform.python_version(),
                'platform': platform.system(), 'machine': platform.machine(),
                'safe_run_once': 'respect_safety' in inspect.signature(self.run_once.set).parameters}

    def backup(self):
        from pathlib import Path
        from ospy.backup import create_system_backup
        path = create_system_backup(reason='mcp')
        return {'name': Path(path).name, 'status': 'created',
                'download': 'Use the authenticated OSPy backup page.'}

    def diagnostics(self):
        from ospy import webpages
        return webpages._system_health_data()

    def register(self, tools, sanitize=lambda value: value):
        self._registered_tools = tools
        def add(name, description, handler, properties=None, required=(), permission='read'):
            def wrapped(**kwargs):
                return sanitize(handler(**kwargs))
            tools.register('ospy', name, description, wrapped,
                           object_schema(properties, required), permission)
        add('status', 'Read irrigation state and safety blocks.', self.api._irrigation_data)
        add('stations', 'Read stations. Indices are zero-based.',
            lambda: [self.api._station_data(s) for s in self.stations.get()])
        add('programs', 'Read programs and their native editor definitions.',
            lambda: [self.api._program_data(p) for p in self.programs.get()])
        add('schedule', 'Read a bounded predicted schedule, including blocked requests.', self.schedule,
            {'hours': {'type': 'integer', 'minimum': 1, 'maximum': 48}, 'limit': LIMIT})
        add('sensors', 'Read sensor values using the OSPy sensor serializer.', self.sensors)
        add('settings', 'Read supported non-secret OSPy settings.', self.settings)
        add('plugins', 'Read installed plugin versions and running state.', self.plugins)
        add('plugin_snapshot', 'Read health, registered cached read data and optional provider data of a running plugin.', self.plugin_snapshot,
            {'plugin': {'type': 'string', 'pattern': '^[a-z][a-z0-9_]{0,63}$'}}, ('plugin',))
        add('system', 'Read OSPy, MCP plugin and Python versions.', self.system)
        add('diagnostics', 'Read core component health.', self.diagnostics)
        add('logs', 'Read recent run or event records; credentials are redacted.', self.logs,
            {'kind': {'type': 'string', 'enum': ['runs', 'events']}, 'limit': LIMIT})
        add('station_start', 'Queue bounded irrigation respecting safety blocks. Does not enable the scheduler.',
            self.start_station, {'station': INTEGER, 'seconds': {'type': 'integer', 'minimum': 1,
                'maximum': 59999}}, ('station', 'seconds'), 'control')
        add('station_stop', 'Stop a station and cancel its Run-Once request.', self.stop_station,
            {'station': INTEGER}, ('station',), 'control')
        add('stop_all', 'Stop all irrigation and DISABLE the scheduler until explicitly enabled.',
            self.stop_all, permission='control')
        add('program_enabled', 'Enable or disable a program; disabling stops its current intervals.',
            self.program_enabled, {'program': INTEGER, 'enabled': BOOLEAN}, ('program', 'enabled'), 'control')
        program_fields = {'name': TEXT, 'enabled': BOOLEAN, 'manual': BOOLEAN,
            'stations': {'type': 'array', 'maxItems': 256, 'uniqueItems': True, 'items': INTEGER},
            'type': {'type': 'integer', 'minimum': 0, 'maximum': 20},
            'type_data': {'type': 'array', 'maxItems': 256},
            'schedule': {'type': 'array', 'maxItems': 256},
            'modulo': {'type': 'integer', 'minimum': 1, 'maximum': 525600},
            'start': {'type': 'string', 'maxLength': 40},
            'group_id': {'type': 'string', 'maxLength': 80},
            'calendar': {'type': 'object'}}
        add('program_update', 'Validate and persist a program edit. Read programs first for native definitions.',
            self.program_update, {'program': INTEGER, 'changes': dict(object_schema(program_fields), minProperties=1)},
            ('program', 'changes'), 'configure')
        add('settings_update', 'Change only explicitly supported non-secret OSPy settings.', self.settings_update,
            {'changes': dict(object_schema(SETTINGS), minProperties=1)}, ('changes',), 'configure')
        add('backup_create', 'Create a local OSPy configuration backup; never returns archive contents or credentials.',
            self.backup, permission='configure')
