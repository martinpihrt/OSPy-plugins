# Integration cases run in a separate process to avoid mixing OSPy global
# singletons with the independent plugin calculation test fixtures.
import sys
import os
from pathlib import Path
core_root = Path(os.environ['OSPY_CORE_ROOT']).resolve()
sys.path.insert(0, str(core_root))
os.chdir(core_root)

"""OSPy lifecycle, UI and model integration for the optional MCP plugin."""
from contextlib import ExitStack, contextmanager
import importlib.util
import inspect
import os
from pathlib import Path
import unittest
from unittest.mock import patch

from tests.test_support import TEST_DATA_DIR
from ospy import i18n  # noqa: F401
from ospy.options import options
from ospy import server
import plugins


class MCPPluginIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        roots = [Path(p) for p in os.environ.get('OSPY_PLUGIN_ROOTS', '').split(os.pathsep) if p]
        cls.root = next((p for p in roots if (p / 'mcp_server' / 'plugin.json').exists()), None)
        if cls.root is None or importlib.util.find_spec('mcp') is None:
            raise unittest.SkipTest('Configure OSPY_PLUGIN_ROOTS and install MCP dependencies')
        cls.saved_enabled = list(options.enabled_plugins)
        cls.stack = ExitStack()
        cls.stack.enter_context(patch.object(plugins, '__file__', str(cls.root / '__init__.py')))
        cls.stack.enter_context(patch.object(plugins, '__path__', list(plugins.__path__) + [str(cls.root)]))
        cls.stack.enter_context(patch.object(plugins, 'plugin_dir',
            lambda module=None: str(cls.root / (module or '').removeprefix('plugins.'))))
        cls.stack.enter_context(patch.object(plugins, 'plugin_data_dir',
            lambda module=None: os.path.join(TEST_DATA_DIR, 'mcp-integration-data')))
        cls.stack.enter_context(patch.object(plugins, 'plugin_docs_dir',
            lambda module=None: os.path.join(TEST_DATA_DIR, 'mcp-integration-docs')))
        options.enabled_plugins = cls.saved_enabled + ['mcp_server']
        plugins.approve_plugin_permissions('mcp_server')
        if not plugins.start_plugin('mcp_server'):
            cls.stack.close()
            options.enabled_plugins = cls.saved_enabled
            raise AssertionError('MCP plugin failed its standard startup checks')
        cls.m = plugins.get('mcp_server')

    @classmethod
    def tearDownClass(cls):
        try:
            plugins.stop_plugin('mcp_server')
            options.enabled_plugins = cls.saved_enabled
        finally:
            cls.stack.close()

    def setUp(self):
        self.m.stop()
        self.m.plugin_options['enabled'] = False
        self.m.plugin_options['use_footer'] = True
        self.m.plugin_options['oauth_enabled'] = False

    def test_read_discovery_keeps_diagnostics_and_core_state_unchanged(self):
        from ospy import webpages
        before = (options.scheduler_enabled, options.manual_mode, list(plugins.running()))
        initial = self.m.health()
        self.assertEqual(initial['status'], 'ok')
        self.assertIsNone(self.m._worker)
        self.m.discover()
        report = self.m.tools().execute('mcp_server__status', {}, lambda permission: permission == 'read')
        self.assertEqual(report['data']['listener_state'], 'disabled')
        self.assertIsNone(self.m._worker)
        self.assertEqual(self.m.health(), initial)
        self.assertIsInstance(webpages._system_health_data(), dict)
        self.assertEqual(before, (options.scheduler_enabled, options.manual_mode, list(plugins.running())))

    def test_existing_core_snapshot_returns_ds_values_over_real_http_without_new_tool_discovery(self):
        import asyncio, json, socket, time
        import httpx
        from types import SimpleNamespace
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from plugins.mcp_server.transport import Worker, build_app
        from test_mcp_sensor_plugins import namespace

        source = namespace('air_temp_humi')
        source['plugin_options'].update(enabled=True, enable_dht=False, ds_enabled=True,
                                       **{'ds%d_enabled' % index: index < 4 for index in range(6)})
        source['DS18B20_LAST_VALID'] = [20.5, 10.0, 0.0, -5.0, None, None]
        source['DS18B20_LAST_VALID_TS'] = [999, 999, 999, 999, 0, 0]
        owner = SimpleNamespace(mcp_register=source['mcp_register'], health=lambda: {'status': 'ok'})
        original_get = plugins.get
        identifier = self.m.store().create('existing-core-only-client')
        token = next(client['token'] for client in self.m.store().clients(True) if client['id'] == identifier)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        states = []
        worker = None
        try:
            with patch.object(plugins, 'running', return_value=['mcp_server', 'air_temp_humi']), \
                    patch.object(plugins, 'get', side_effect=lambda module: owner if module == 'air_temp_humi' else original_get(module)), \
                    patch.object(type(options), 'save') as save:
                application = build_app(self.m.store(), self.m.tools(), hosts=['127.0.0.1:*'],
                                        origins=[], version=self.m.VERSION, discover=self.m.discover)
                worker = Worker(self.m.runtime, lambda: application, '127.0.0.1', port, states.append)
                deadline = time.monotonic() + 5
                while 'running' not in states and time.monotonic() < deadline:
                    time.sleep(.02)
                self.assertIn('running', states)

                async def run():
                    async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + token}) as client:
                        async with streamable_http_client('http://127.0.0.1:{}/mcp'.format(port), http_client=client) as (read, write, _):
                            async with ClientSession(read, write) as session:
                                await session.initialize()
                                # Deliberately never list/call the newly registered plugin tools.
                                response = await session.call_tool('ospy__plugin_snapshot', {'plugin': 'air_temp_humi'})
                                self.assertFalse(response.isError)
                                data = json.loads(response.content[0].text)
                                self.assertEqual(data['provider_status'], 'not_supported')
                                self.assertEqual(data['read_status'], 'ok')
                                self.assertIn('air_temp_humi__ds18b20', data['read_tools'])
                                readings = data['read_data']['readings']
                                self.assertEqual([reading['value'] for reading in readings[2:6]], [20.5, 10, 0, -5])
                                self.assertTrue(all(reading['measurement_valid'] for reading in readings[2:6]))
                                self.assertEqual(readings[0]['status'], 'disabled')
                asyncio.run(run())
                save.assert_not_called()
        finally:
            if worker is not None:
                worker.stop()
            self.m.store().update(identifier, 'delete')

    def test_native_reads_and_versions(self):
        tools = self.m.tools()
        self.assertEqual(len(tools.entries), 18)
        for name in ('status', 'stations', 'programs', 'sensors', 'settings', 'plugins', 'system', 'logs', 'diagnostics'):
            with self.subTest(tool=name):
                result = tools.execute('ospy__' + name, {}, lambda p: True)
                self.assertIsInstance(result, (dict, list))
        system = tools.execute('ospy__system', {}, lambda p: True)
        from ospy.runonce import run_once
        self.assertEqual(system['safe_run_once'], 'respect_safety' in inspect.signature(run_once.set).parameters)
        self.assertEqual(system['plugin'], self.m.VERSION)

    def test_native_sensors_are_structured_json_over_the_actual_mcp_transport(self):
        import asyncio, json, socket, time
        import httpx
        from mcp import ClientSession
        from mcp.client.streamable_http import streamable_http_client
        from ospy.sensors import _Sensor
        from api.v1 import api
        from plugins.mcp_server.transport import Worker, build_app

        class FiniteSensors:
            def __init__(self):self.items=[]
            def get(self):return self.items[:]
            def __getitem__(self,index):raise AssertionError('Do not iterate the legacy collection')
        collection=FiniteSensors()
        for index,value in enumerate((5.8,-127,'')):
            sensor=object.__new__(_Sensor)
            sensor.__dict__.update(_sensors=collection,name='Probe {}'.format(index),enabled=True,
                manufacturer=0,sens_type=5,multi_type=0,com_type=0,response=index!=2,
                last_read_value=[value]+['']*9,last_response=12345,
                last_response_datetime='2026-12-24 12:00:00')
            collection.items.append(sensor)
        with patch.object(api,'sensors',collection),patch.object(options,'temp_unit','C'), \
                patch.object(type(options),'save') as save:
            identifier=self.m.store().create('sensor-response-test')
            token=next(c['token'] for c in self.m.store().clients(True) if c['id']==identifier)
            with socket.socket() as sock:
                sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            states=[]
            worker=Worker(self.m.runtime,lambda:build_app(self.m.store(),self.m.tools(),
                ['127.0.0.1:{}'.format(port)],[],self.m.VERSION),'127.0.0.1',port,states.append)
            try:
                deadline=time.monotonic()+10
                while 'running' not in states and time.monotonic()<deadline:time.sleep(.02)
                self.assertIn('running',states)
                async def run():
                    async with httpx.AsyncClient(headers={'Authorization':'Bearer '+token}) as client:
                        async with streamable_http_client('http://127.0.0.1:{}/mcp'.format(port),http_client=client) as (read,write,_):
                            async with ClientSession(read,write) as session:
                                await session.initialize()
                                response=await session.call_tool('ospy__sensors',{})
                                self.assertFalse(response.isError)
                                data=json.loads(response.content[0].text)
                                self.assertEqual(len(data),3)
                                self.assertTrue(all(isinstance(row,dict) for row in data))
                                self.assertEqual(data[0]['id'],'sensor-0')
                                self.assertEqual(data[0]['name'],'Probe 0')
                                self.assertEqual(data[0]['last_response_datetime'],'2026-12-24 12:00:00')
                                self.assertEqual(data[0]['display']['reading'],dict(value=5.8,unit='C',status='ok'))
                                self.assertEqual(data[1]['display']['reading']['status'],'probe_error')
                                self.assertEqual(data[2]['display']['reading']['status'],'pending')
                                self.assertFalse(data[2]['display']['connected'])
                                self.assertNotIn('_Sensor object',response.content[0].text)
                asyncio.run(run())
                save.assert_not_called()
            finally:
                worker.stop()
                self.m.store().update(identifier,'delete')

    def test_credentials_live_under_the_configured_core_data_directory(self):
        expected = Path(TEST_DATA_DIR) / 'mcp/mcp.sqlite3'
        self.assertEqual(Path(self.m.store().path), expected)

    def test_safe_station_request_and_duration_limit_without_hardware(self):
        from ospy.stations import stations
        from ospy.runonce import run_once
        from ospy.inputs import inputs
        from ospy.options import rain_blocks
        station = next(s for s in stations.get() if not s.is_master and not s.is_master_two and not s.is_master_by_program)
        if 'respect_safety' not in inspect.signature(run_once.set).parameters:
            with self.assertRaisesRegex(ValueError, 'core_upgrade_required'):
                self.m.tools().execute('ospy__station_start', {'station': station.index, 'seconds': 10}, lambda p: True)
            return
        previous = {k: getattr(options, k) for k in ('scheduler_enabled', 'manual_mode')}
        enabled = station.enabled
        try:
            station.enabled = True
            options.scheduler_enabled = True
            options.manual_mode = False
            run_once.clear()
            tools = self.m.tools()
            with patch.object(inputs, 'rain_sensed', return_value=False), patch.object(rain_blocks, 'seconds_left', return_value=0):
                result = tools.execute('ospy__station_start', {'station': station.index, 'seconds': 10}, lambda p: True)
                self.assertEqual(result['status'], 'queued')
                self.assertTrue(run_once.respect_safety)
                self.assertEqual(run_once._station_seconds[station.index], 10)
                with self.assertRaises(ValueError):
                    tools.execute('ospy__station_start', {'station': station.index, 'seconds': 601}, lambda p: True)
                run_once.clear()
                options.scheduler_enabled = False
                with self.assertRaisesRegex(ValueError, 'safety_block'):
                    tools.execute('ospy__station_start', {'station': station.index, 'seconds': 10}, lambda p: True)
        finally:
            run_once.clear()
            station.enabled = enabled
            for key, value in previous.items():
                setattr(options, key, value)

    def test_reject_invalid_settings_before_mutation(self):
        tools = self.m.tools()
        original = options.name
        with self.assertRaises(ValueError):
            tools.execute('ospy__settings_update', {'changes': {'name': 'changed', 'admin_password': 'secret'}}, lambda p: True)
        self.assertEqual(options.name, original)

    def test_program_edit_uses_validated_candidate_and_persists(self):
        from ospy.programs import programs
        candidate = programs.create_program()
        programs.add_program(candidate)
        try:
            index = candidate.index
            with patch.object(type(options), 'save', autospec=True) as save:
                self.m.tools().execute('ospy__program_update',
                    {'program': index, 'changes': {'enabled': False}}, lambda p: True)
                self.assertFalse(candidate.enabled)
                save.assert_called_with(options, candidate, index)
            with self.assertRaises(ValueError):
                self.m.tools().execute('ospy__program_update',
                    {'program': index, 'changes': {'name': 'bad', 'unknown': 1}}, lambda p: True)
            self.assertNotEqual(candidate.name, 'bad')
        finally:
            programs.remove_program(candidate.index)

    def test_redaction_and_rendering_escape_client_names(self):
        import web
        from ospy.helpers import template_globals
        cid = self.m.store().create('<script>alert(1)</script>')
        client = next(c for c in self.m.store().clients(True) if c['id'] == cid)
        try:
            sanitized = self.m.sanitize({'token': client['token'], 'message': 'Bearer ' + client['token']})
            self.assertNotIn(client['token'], str(sanitized))
            with patch.object(server, 'session', {'category': 'admin', 'csrf_token': 'test-csrf'}):
                template = web.template.Template((self.root / 'mcp_server/templates/mcp_server.html').read_text(encoding='utf-8'), filename='mcp_server.html', globals=template_globals())
                rendered = str(template(self.m.plugin_options, [client], self.m.store().history(), self.m.health(), '', ['mcp'], '1.0.0'))
                self.assertNotIn('<script>alert(1)</script>', rendered)
                self.assertIn('&lt;script&gt;', rendered)
                self.assertIn('test-csrf', rendered)
                help_template = web.template.Template((self.root / 'mcp_server/templates/mcp_server_help.html').read_text(encoding='utf-8'), filename='mcp_server_help.html', globals=template_globals())
                rendered_help = str(help_template())
                self.assertIn('bearer_token_env_var', rendered_help)
                self.assertEqual(rendered_help.count('href="/plugins/mcp_server/settings"'), 2)
                self.assertIn(_('Back'), rendered_help)
        finally:
            self.m.store().update(cid, 'delete')

    def test_admin_only_and_csrf_checks(self):
        import web
        web.ctx.headers = []
        with patch.object(self.m.ProtectedPage, '__init__', return_value=None), patch.object(web, 'header'):
            with patch.object(server, 'session', {'category': 'user'}):
                with self.assertRaises(web.forbidden):
                    self.m.AdminPage()
            with patch.object(server, 'session', {'category': 'admin'}):
                page = self.m.settings_page()
        with patch.object(web, 'input', return_value=web.storage(action='create', name='bad')), patch.object(self.m, 'verify_csrf', side_effect=web.forbidden()):
            with self.assertRaises(web.forbidden):
                page.POST()

    def test_discovery_replaces_owner_and_hides_stopped_plugin(self):
        from types import SimpleNamespace
        def hook(register):
            register('status', 'Read monitor state', lambda: {'ok': True},
                     {'type': 'object', 'properties': {}})
        owner = SimpleNamespace(mcp_register=hook)
        with patch.object(plugins, 'running', return_value=['monitor']), patch.object(plugins, 'get', return_value=owner):
            self.m.discover()
            self.assertIn('monitor__status', self.m.tools().entries)
            self.assertTrue(self.m.owner_active('monitor'))
        with patch.object(plugins, 'running', return_value=[]):
            self.assertFalse(self.m.owner_active('monitor'))
            self.m.discover()
            self.assertNotIn('monitor__status', self.m.tools().entries)

    def test_dependency_readiness_after_restart_in_page_and_polling(self):
        import json
        import re
        from builtins import _
        with patch.object(self.m, '_installer', None), self.route_app() as (app, session):
            for missing in ([], ['mcp']):
                with self.subTest(missing=missing), patch.object(self.m, 'missing_dependencies', return_value=missing):
                    state = json.loads(app.request('/plugins/mcp_server/status.json').data)
                    job = state['installation']
                    expected = _('No dependency installation has been started.') if missing else _('Ready')
                    self.assertEqual(job['message'], expected)
                    self.assertEqual(job['phase'], 'idle' if missing else 'ready')
                    self.assertFalse(job['active'])
                    self.assertEqual(job['output'], [])
                    self.assertEqual(job['started'], 0)
                    response = app.request('/plugins/mcp_server/settings')
                    self.assertEqual(response.status, '200 OK')
                    rendered = re.search(r'id="mcpInstallMessage"[^>]*>(.*?)</p>', response.data.decode(), re.S)
                    self.assertEqual(rendered.group(1), expected)

    def test_existing_installer_result_is_not_replaced_by_dependency_readiness(self):
        from unittest.mock import Mock
        for phase in ('installing', 'failed', 'installed'):
            snapshot = dict(phase=phase, active=phase == 'installing', output=['diagnostic output'],
                            message='installer result', started=1, finished=2, returncode=0)
            installer = Mock()
            installer.snapshot.return_value = snapshot
            with self.subTest(phase=phase), patch.object(self.m, '_installer', installer), patch.object(self.m, 'missing_dependencies', return_value=[]):
                self.assertEqual(self.m.public_state()['installation'], snapshot)

    def test_dependency_install_is_fixed_and_never_uses_shell(self):
        from unittest.mock import Mock
        process = Mock(returncode=0)
        process.poll.return_value = 0
        # This checks command execution, not persisted footer/audit reporting.
        with patch.object(self.m.dependencies.subprocess, 'Popen', return_value=process) as popen, patch.object(self.m, 'missing_dependencies', return_value=[]), patch.object(self.m, 'installation_report'):
            self.m.install_dependencies()
            self.m._installer.join(10)
            self.assertFalse(self.m._installer.is_alive())
            command = popen.call_args.args[0]
            self.assertEqual(command[1:4], ['-m', 'pip', 'install'])
            self.assertEqual(tuple(command[-len(self.m.REQUIREMENTS):]), self.m.REQUIREMENTS)
            self.assertNotIn('shell', popen.call_args.kwargs)

    def test_footer_status_has_standard_settings_button_and_no_duplicates(self):
        import json
        from ospy import webpages
        with patch.object(webpages, 'pluginFtr', []), patch.object(options, 'show_plugin_data', True):
            self.m.plugin_options['use_footer'] = True
            self.m.report('running')
            self.m.report('installed')
            entries = [e for e in webpages.pluginFtr if e.get('plugin') == 'mcp_server']
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]['button'], 'mcp_server/settings')
            self.assertEqual(entries[0]['val'], self.m.state_text('installed'))
            import web
            web.ctx.headers = []
            api = webpages.api_plugin_data.__new__(webpages.api_plugin_data)
            data = json.loads(api.GET())
            self.assertEqual(data['fdata'][0]['button'], 'mcp_server/settings')

    def test_footer_hidden_state_survives_reports_and_disabled_start(self):
        from ospy import webpages
        other = {'plugin': 'another_monitor', 'label': 'Other', 'val': 'OK'}
        with patch.object(webpages, 'pluginFtr', [other]):
            self.m.plugin_options['use_footer'] = True
            self.m.report('running')
            self.assertEqual(len(webpages.pluginFtr), 2)
            self.m.plugin_options['use_footer'] = False
            self.m.start()
            self.assertEqual(webpages.pluginFtr, [other])
            self.m.report('installed')
            self.assertEqual(webpages.pluginFtr, [other])
            self.m.plugin_options['use_footer'] = True
            self.m.start()
            entries = [e for e in webpages.pluginFtr if e.get('plugin') == 'mcp_server']
            self.assertEqual(len(entries), 1)
            self.assertEqual(entries[0]['val'], self.m.state_text('installed'))

    def test_footer_only_save_keeps_listener_and_updates_home_immediately(self):
        from urllib.parse import urlencode
        from ospy import webpages
        from types import SimpleNamespace
        worker = SimpleNamespace()
        original_enabled = self.m.plugin_options['enabled']
        try:
            self.m.plugin_options['enabled'] = True
            self.m.plugin_options['use_footer'] = True
            with patch.object(webpages, 'pluginFtr', []), patch.object(self.m, '_worker', worker), \
                    patch.object(self.m, 'stop') as stop, patch.object(self.m, 'start') as start:
                self.m.report('running')
                with self.route_app() as (app, session):
                    for visible in (False, True, False):
                        settings = dict(self.m.plugin_options, action='save', csrf='route-csrf', enabled='on')
                        if visible:
                            settings['use_footer'] = 'on'
                        else:
                            settings.pop('use_footer', None)
                        response = app.request('/plugins/mcp_server/settings', method='POST', data=urlencode(settings))
                        self.assert_settings_redirect(response)
                        self.assertEqual(self.m.plugin_options['use_footer'], visible)
                        self.assertEqual(bool(webpages.pluginFtr), visible)
                        self.assertIs(self.m._worker, worker)
                        self.assertEqual(self.m._state, 'running')
                        self.assertEqual(options[self.m.plugin_options._plugin]['use_footer'], visible)
                stop.assert_not_called()
                start.assert_not_called()
        finally:
            self.m.plugin_options['enabled'] = original_enabled

    def test_footer_visibility_persists_through_standard_plugin_restart(self):
        from urllib.parse import urlencode
        from ospy import webpages
        with patch.object(webpages, 'pluginFtr', []):
            self.m.plugin_options['use_footer'] = True
            with self.route_app() as (app, session):
                settings = dict(self.m.plugin_options, action='save', csrf='route-csrf')
                settings.pop('enabled', None)
                settings.pop('use_footer', None)
                self.assert_settings_redirect(app.request('/plugins/mcp_server/settings',
                    method='POST', data=urlencode(settings)))
                rendered = app.request('/plugins/mcp_server/settings').data.decode('utf-8')
                self.assertIn('name="use_footer"', rendered)
                self.assertIn('id="mcpUseFooter"', rendered)
                self.assertNotIn('name="use_footer" aria-label="' + _('Show in footer') + '" checked', rendered)
            self.assertFalse(self.m.plugin_options['use_footer'])
            self.assertTrue(self.m.plugin_options._defaults['use_footer'])
            plugins.stop_plugin('mcp_server')
            self.assertFalse(webpages.pluginFtr)
            self.assertTrue(plugins.start_plugin('mcp_server'))
            self.__class__.m = plugins.get('mcp_server')
            self.assertFalse(self.m.plugin_options['use_footer'])
            self.assertFalse(webpages.pluginFtr)


    @contextmanager
    def route_app(self):
        import web
        from ospy.helpers import template_globals
        from tests.test_web_routes import FakeSession
        session = FakeSession(validated=True, pages=[], category='admin',
                              visitor='MCP test administrator', ip='192.0.2.10', csrf_token='route-csrf')
        renderer = web.template.render(str(self.root / 'mcp_server/templates'),
                                       globals=template_globals(), cache=False)
        with ExitStack() as stack:
            stack.enter_context(patch.object(server, 'session', session))
            for page in (self.m.settings_page, self.m.status_json, self.m.install_json, self.m.help_page, self.m.consent_page):
                stack.enter_context(patch.object(page, 'plugin_render', renderer, create=True))
            if importlib.util.find_spec('ospy.mcp_bridge') is not None:
                from ospy import mcp_bridge
                app = web.application(('/mcp_authorize', mcp_bridge.consent_page, '/plugins', plugins.get_app()), {})
            else:
                app = web.application(('/plugins', plugins.get_app()), {})
            yield app, session

    def assert_settings_redirect(self, response):
        from urllib.parse import urlsplit
        self.assertEqual(response.status, '303 See Other')
        self.assertEqual(urlsplit(response.headers['Location']).path, '/plugins/mcp_server/settings')

    def test_client_actions_redirect_to_the_mounted_settings_page_once(self):
        from urllib.parse import urlencode
        url = '/plugins/mcp_server/settings'
        name = 'Mounted redirect regression client'
        identifier = None
        try:
            with self.route_app() as (app, session):
                response = app.request(url, method='POST', data=urlencode({
                    'action': 'create', 'name': name, 'read': 'on', 'csrf': 'route-csrf'}))
                self.assert_settings_redirect(response)
                identifier = next(c['id'] for c in self.m.store().clients() if c['name'] == name)
                rendered = app.request(url)
                self.assertEqual(rendered.status, '200 OK')
                self.assertIn(name.encode(), rendered.data)
                self.assertNotIn(b'Plugin version:', rendered.data)
                self.assertNotIn(b'OSPy:', rendered.data)
                for action in ('permissions', 'rotate', 'revoke', 'delete'):
                    with self.subTest(action=action):
                        response = app.request(url, method='POST', data=urlencode({
                            'action': action, 'client': identifier, 'read': 'on', 'csrf': 'route-csrf'}))
                        self.assert_settings_redirect(response)
                identifier = None
        finally:
            if identifier is not None:
                self.m.store().update(identifier, 'delete')

    def test_save_and_non_javascript_install_stay_on_settings(self):
        from urllib.parse import urlencode
        with self.route_app() as (app, session):
            settings = dict(self.m.plugin_options, action='save', csrf='route-csrf')
            settings.pop('enabled', None)
            self.assert_settings_redirect(app.request('/plugins/mcp_server/settings',
                method='POST', data=urlencode(settings)))
            with patch.object(self.m, 'install_dependencies') as install:
                response = app.request('/plugins/mcp_server/settings', method='POST',
                    data='action=install&csrf=route-csrf')
                self.assert_settings_redirect(response)
                install.assert_called_once()

    def test_ajax_install_returns_progress_without_redirect_and_requires_csrf(self):
        import json
        with self.route_app() as (app, session), patch.object(self.m, 'install_dependencies') as install:
            response = app.request('/plugins/mcp_server/install.json', method='POST',
                                   data='action=install&csrf=route-csrf')
            self.assertEqual(response.status, '202 Accepted')
            self.assertNotIn('Location', response.headers)
            self.assertIn('installation', json.loads(response.data))
            install.assert_called_once()
            install.reset_mock()
            response = app.request('/plugins/mcp_server/install.json', method='POST',
                                   data='action=install&csrf=wrong')
            self.assertEqual(response.status, '403 Forbidden')
            install.assert_not_called()

    def test_status_progress_redacts_client_tokens_and_index_credentials(self):
        import json
        identifier = self.m.store().create('Progress redaction test')
        client = next(c for c in self.m.store().clients(True) if c['id'] == identifier)
        previous = self.m._installer
        try:
            installer = self.m.DependencyInstaller(self.m.runtime, self.m.REQUIREMENTS,
                lambda: [], lambda state: None, redact=self.m.sanitize)
            installer._append('https://index-user:index-password@example.org/simple?token=index-secret ' + client['token'])
            self.m._installer = installer
            with self.route_app() as (app, session):
                response = app.request('/plugins/mcp_server/status.json')
            self.assertEqual(response.status, '200 OK')
            payload = response.data.decode('utf-8')
            self.assertIn('installation', json.loads(payload))
            for secret in ('index-password', 'index-secret', client['token']):
                self.assertNotIn(secret, payload)
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
        finally:
            self.m._installer = previous
            self.m.store().update(identifier, 'delete')


    @contextmanager
    def oauth_context(self):
        from plugins.mcp_server import oauth_ui
        saved = {k:self.m.plugin_options[k] for k in ('enabled','oauth_enabled','oauth_resource')}
        previous = self.m._oauth
        with ExitStack() as stack:
            for name,value in dict(no_password=False,first_installation=False,admin_user='mcp-admin',
                    password_hash='test-hash-not-a-real-password',password_salt='test-salt',
                    two_factor_method='none',two_factor_secret='').items():
                stack.enter_context(patch.object(options,name,value))
            self.m._oauth = None
            self.m.plugin_options['enabled'] = True
            self.m.plugin_options['oauth_enabled'] = True
            self.m.plugin_options['oauth_resource'] = 'https://controller.example/mcp'
            try:yield oauth_ui
            finally:
                for key,value in saved.items():self.m.plugin_options[key]=value
                self.m._oauth=previous

    def new_oauth_request(self):
        import secrets
        provider=self.m.get_oauth_provider()
        client=dict(client_id=secrets.token_hex(16),client_name='<script>untrusted client</script>',
            redirect_uris=['https://chatgpt.example/callback'],token_endpoint_auth_method='none',scope='read control')
        provider.store.register(client)
        return provider.store.begin(client,dict(scopes=['read','control'],resource=provider.store.resource,
            code_challenge='a'*43,redirect_uri=client['redirect_uris'][0],redirect_uri_provided_explicitly=True,state='state'))

    def test_oauth_consent_read_default_csrf_escaping_and_callback(self):
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.skipTest('OAuth consent requires the companion OSPy update')
        from urllib.parse import urlencode, urlsplit, parse_qs
        with self.oauth_context(), self.route_app() as (app,session):
            session.visitor='mcp-admin'
            identifier=self.new_oauth_request()
            response=app.request('/mcp_authorize?'+urlencode({'request':identifier}))
            self.assertEqual(response.status,'200 OK',response.data)
            body=response.data.decode()
            self.assertIn('&lt;script&gt;untrusted client&lt;/script&gt;',body)
            self.assertIn('name="read" checked',body)
            self.assertNotIn('name="control" checked',body)
            self.assertEqual(response.headers['X-Frame-Options'],'DENY')
            form=dict(request=identifier,action='approve',read='on',csrf='wrong')
            self.assertEqual(app.request('/mcp_authorize',method='POST',data=urlencode(form)).status,'403 Forbidden')
            self.assertIsNotNone(self.m.get_oauth_provider().store.pending(identifier))
            form['csrf']='route-csrf'
            response=app.request('/mcp_authorize',method='POST',data=urlencode(form))
            self.assertEqual(response.status,'303 See Other',response.data)
            callback=urlsplit(response.headers['Location'])
            self.assertEqual(callback.netloc,'chatgpt.example')
            query=parse_qs(callback.query)
            self.assertEqual(query['state'],['state'])
            self.assertEqual(query['iss'],['https://controller.example/mcp/oauth'])
            provider=self.m.get_oauth_provider()
            with provider.store.base.connect() as db:
                from plugins.mcp_server.oauth_store import digest
                import json
                data=json.loads(db.execute('SELECT data FROM oauth_codes WHERE digest=?',(digest(query['code'][0]),)).fetchone()[0])
            self.assertEqual(data['scopes'],['read'])
            self.assertIsNone(provider.store.pending(identifier))

    def test_oauth_connection_delete_is_selective_admin_csrf_protected_and_identifiable(self):
        from urllib.parse import urlencode
        with self.oauth_context(), self.route_app() as (app, session):
            session.visitor = 'mcp-admin'
            provider = self.m.get_oauth_provider()
            url = '/plugins/mcp_server/settings'
            for revoked in (False, True):
                with self.subTest(revoked=revoked):
                    request, code = provider.store.approve(self.new_oauth_request(), 'mcp-admin', ['read'], True)
                    client_id = request['client_id']
                    try:
                        target = provider.store.exchange_code(client_id, code)
                        target_id = provider.store.access(target['access_token'])['grant_id']
                        other_request = provider.store.begin(provider.store.client(client_id), dict(request, scopes=['read', 'control']))
                        _, other_code = provider.store.approve(other_request, 'mcp-admin', ['read', 'control'], True)
                        survivor = provider.store.exchange_code(client_id, other_code)
                        if revoked:
                            provider.store.revoke(target_id)
                        body = app.request(url).data.decode('utf-8')
                        self.assertIn('value="oauth_delete_grant"', body)
                        self.assertIn('data-confirm=', body)
                        self.assertGreaterEqual(body.count(client_id), 3)
                        self.assertIn('control, read', body)
                        form = dict(action='oauth_delete_grant', grant=target_id, csrf='wrong', configure='on')
                        self.assertEqual(app.request(url, method='POST', data=urlencode(form)).status, '403 Forbidden')
                        self.assertIn(target_id, [g['id'] for g in provider.store.grants()])
                        form['csrf'] = 'route-csrf'
                        session.category = 'user'
                        # The outer plugin router may render its access-denied notice with 200.
                        with patch.object(provider.store, 'delete_grant', wraps=provider.store.delete_grant) as delete:
                            response = app.request(url, method='POST', data=urlencode(form))
                            self.assertNotEqual(response.status, '303 See Other')
                            delete.assert_not_called()
                        self.assertIn(target_id, [g['id'] for g in provider.store.grants()])
                        session.category = 'admin'
                        self.assert_settings_redirect(app.request(url, method='POST', data=urlencode(form)))
                        self.assertNotIn(target_id, [g['id'] for g in provider.store.grants()])
                        self.assertIsNone(provider.store.access(target['access_token']))
                        self.assertIsNone(provider.store.refresh(client_id, target['refresh_token']))
                        self.assertEqual(provider.store.access(survivor['access_token'])['permissions'], ['control', 'read'])
                        self.assertIsNotNone(provider.store.client(client_id))
                        self.assertNotIn('name="grant" value="' + target_id + '"', app.request(url).data.decode())
                    finally:
                        session.category = 'admin'
                        provider.store.delete_client(client_id)


    def test_oauth_permissions_edit_requires_fresh_consent(self):
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.skipTest('OAuth consent requires the companion OSPy update')
        from urllib.parse import urlencode, urlsplit, parse_qs
        with self.oauth_context(), self.route_app() as (app, session):
            session.visitor = 'mcp-admin'
            provider = self.m.get_oauth_provider()
            identifier = self.new_oauth_request()
            request, code = provider.store.approve(identifier, 'mcp-admin', ['read'], True)
            client_id = request['client_id']
            try:
                first = provider.store.exchange_code(client_id, code)
                grant_id = provider.store.access(first['access_token'])['grant_id']
                url = '/plugins/mcp_server/settings'
                rendered = app.request(url)
                self.assertEqual(rendered.status, '200 OK', rendered.data)
                self.assertIn(b'value="oauth_permissions"', rendered.data)
                form = dict(action='oauth_permissions', grant=grant_id, read='on', control='on', csrf='wrong')
                self.assertEqual(app.request(url, method='POST', data=urlencode(form)).status, '403 Forbidden')
                self.assertIsNotNone(provider.store.access(first['access_token']))
                form['csrf'] = 'route-csrf'
                self.assert_settings_redirect(app.request(url, method='POST', data=urlencode(form)))
                self.assertIsNone(provider.store.access(first['access_token']))
                self.assertEqual(next(g for g in provider.store.grants() if g['id'] == grant_id)['requested_scopes'], ['control','read'])
                self.assertIn(b'control, read', app.request(url).data)
                reconnect = provider.store.begin(provider.store.client(client_id), dict(request,
                    scopes=['read','control','configure']))
                response = app.request('/mcp_authorize?'+urlencode({'request':reconnect}))
                self.assertEqual(response.status, '200 OK', response.data)
                self.assertIn(b'name="read" checked', response.data)
                self.assertIn(b'name="control" checked', response.data)
                self.assertNotIn(b'name="configure"', response.data)
                consent = dict(request=reconnect, action='approve', read='on', control='on', csrf='route-csrf')
                response = app.request('/mcp_authorize', method='POST', data=urlencode(consent))
                self.assertEqual(response.status, '303 See Other', response.data)
                code = parse_qs(urlsplit(response.headers['Location']).query)['code'][0]
                fresh = provider.store.exchange_code(client_id, code)
                self.assertEqual(set(fresh['scope'].split()), {'read','control'})
                self.assertIsNone(provider.store.access(first['access_token']))
            finally:
                provider.store.delete_client(client_id)

    def test_oauth_login_return_and_metadata_only_when_enabled(self):
        import importlib.util
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.skipTest('OAuth login integration requires the companion OSPy update')
        from ospy import mcp_bridge
        from urllib.parse import urlencode,urlsplit
        import json,web
        with self.oauth_context(),self.route_app() as (plugin_app,session):
            identifier=self.new_oauth_request()
            session.validated=False
            response=plugin_app.request('/mcp_authorize?'+urlencode({'request':identifier}))
            self.assertEqual(response.status,'303 See Other')
            self.assertEqual(urlsplit(response.headers['Location']).path,'/login')
            self.assertEqual(session['mcp_oauth_return'],identifier)
            session.validated=True;session.visitor='mcp-admin'
            class Continue:
                def GET(self):mcp_bridge.continue_login();return 'home'
            app=web.application(('/',Continue,'/metadata/([^/]+)/(.*)',mcp_bridge.metadata_page),{})
            response=app.request('/')
            self.assertEqual(urlsplit(response.headers['Location']).path,'/mcp_authorize')
            self.assertNotIn('mcp_oauth_return',session)
            response=app.request('/metadata/authorization-server/mcp/oauth')
            self.assertEqual(json.loads(response.data)['issuer'],'https://controller.example/mcp/oauth')
            self.m.plugin_options['oauth_enabled']=False
            self.assertEqual(app.request('/metadata/authorization-server/mcp/oauth').status,'404 Not Found')

    def test_oauth_owner_requires_actual_password_admin_and_revokes_after_change(self):
        from types import SimpleNamespace
        from ospy.users import users
        with self.oauth_context() as ui,self.route_app() as (app,session):
            session.visitor='mcp-admin'
            first=ui.owner_state('mcp-admin')
            self.assertTrue(first);self.assertEqual(ui.current_admin(),'mcp-admin')
            with patch.object(options,'no_password',True):self.assertIsNone(ui.owner_state('mcp-admin'))
            with patch.object(options,'first_installation',True):self.assertIsNone(ui.owner_state('mcp-admin'))
            with patch.object(options,'password_hash','changed'):self.assertNotEqual(first,ui.owner_state('mcp-admin'))
            session.validated=False;self.assertIsNone(ui.current_admin());session.validated=True
            session.category='user';self.assertIsNone(ui.current_admin());session.category='admin'
            account=SimpleNamespace(category='2',password_hash='hash',password_salt='salt',two_factor_method='none',two_factor_secret='')
            with patch.object(users,'find_by_name',return_value=account):
                self.assertTrue(ui.owner_state('additional-admin'))
                account.category='1';self.assertIsNone(ui.owner_state('additional-admin'))

    def test_oauth_denial_and_wrong_session_cannot_issue_code(self):
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.skipTest('OAuth consent requires the companion OSPy update')
        from urllib.parse import urlencode,parse_qs,urlsplit
        with self.oauth_context(),self.route_app() as (app,session):
            session.visitor='mcp-admin'
            identifier=self.new_oauth_request()
            form=dict(request=identifier,action='approve',read='on',csrf='route-csrf')
            self.assertEqual(app.request('/mcp_authorize',method='POST',data=urlencode(form)).status,'403 Forbidden')
            app.request('/mcp_authorize?'+urlencode({'request':identifier}))
            form['action']='deny'
            response=app.request('/mcp_authorize',method='POST',data=urlencode(form))
            query=parse_qs(urlsplit(response.headers['Location']).query)
            self.assertEqual(query['error'],['access_denied']);self.assertNotIn('code',query)
            session.category='user';identifier=self.new_oauth_request()
            self.assertEqual(app.request('/mcp_authorize?'+urlencode({'request':identifier})).status,'403 Forbidden')

    def test_oauth_existing_password_login_resumes_explicit_consent(self):
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.skipTest('OAuth consent requires the companion OSPy update')
        from ospy import webpages, mcp_bridge
        from ospy.helpers import password_hash
        from urllib.parse import urlencode, urlsplit
        import web
        with self.oauth_context(), self.route_app() as (plugin_app, session):
            options.password_hash = password_hash('isolated-test-password', options.password_salt)
            session.validated=False;session.category='public';session.visitor='Unknown'
            identifier=self.new_oauth_request()
            response=plugin_app.request('/mcp_authorize?'+urlencode({'request':identifier}))
            self.assertEqual(urlsplit(response.headers['Location']).path,'/login')
            login_app=web.application(('/login',webpages.login_page,'/',webpages.home_page),{})
            with patch.object(webpages,'report_login'),patch.object(webpages.autologin,'revoke_cookie_token'):
                response=login_app.request('/login',method='POST',data=urlencode(dict(username='mcp-admin',
                    password='isolated-test-password',csrf='route-csrf')))
            self.assertEqual(response.status,'303 See Other',response.data)
            self.assertTrue(session.validated)
            response=login_app.request('/')
            self.assertEqual(urlsplit(response.headers['Location']).path,'/mcp_authorize')
            self.assertIsNotNone(self.m.get_oauth_provider().store.pending(identifier))
            # Login only resumes the page; no consent/code has been issued yet.
            response=plugin_app.request('/mcp_authorize?'+urlencode({'request':identifier}))
            self.assertEqual(response.status,'200 OK',response.data)

    def test_oauth_configuration_requires_secure_login_and_canonical_allowed_host(self):
        if importlib.util.find_spec('ospy.mcp_bridge') is None:
            self.assertIsNone(self.m.get_oauth_provider())
            return
        with self.oauth_context(), self.route_app() as (app,session):
            session.visitor='mcp-admin'
            values=dict(self.m.plugin_options,oauth_enabled='on',enabled='on',allowed_hosts='controller.example')
            self.assertTrue(self.m.normalize_settings(values)['oauth_enabled'])
            for url in ('http://controller.example/mcp','https://controller.example/mcp?token=x','https://controller.example/other'):
                with self.assertRaises(ValueError):self.m.normalize_settings(dict(values,oauth_resource=url))
            with self.assertRaises(ValueError):self.m.normalize_settings(dict(values,allowed_hosts='localhost:8765'))
            with patch.object(options,'no_password',True):
                with self.assertRaises(ValueError):self.m.normalize_settings(values)

    def test_oauth_system_backup_keeps_grants_refresh_and_revocation(self):
        import tempfile
        from ospy import backup
        from plugins.mcp_server.security import Store
        from plugins.mcp_server.oauth_store import OAuthStore
        with self.oauth_context() as ui,tempfile.TemporaryDirectory() as directory:
            root=Path(directory);base=Store(root/'ospy/data/mcp/mcp.sqlite3')
            oauth=OAuthStore(base,'https://controller.example/mcp',ui.owner_state)
            client=dict(client_id='backup-test-client-123',client_name='Backup test',redirect_uris=['https://chatgpt.example/callback'],token_endpoint_auth_method='none')
            oauth.register(client)
            request=oauth.begin(client,dict(scopes=['read'],resource=oauth.resource,code_challenge='a'*43,
                redirect_uri=client['redirect_uris'][0],redirect_uri_provided_explicitly=True,state='state'))
            _,code=oauth.approve(request,'mcp-admin',['read'],True)
            pair=oauth.exchange_code(client['client_id'],code)
            archive=backup.create_system_backup(root=root)
            target=root/'restored';staging,_=backup.stage_restore(archive,root=target)
            backup.apply_staged_restore(staging,root=target)
            restored=OAuthStore(Store(target/'ospy/data/mcp/mcp.sqlite3'),oauth.resource,ui.owner_state)
            self.assertIsNotNone(restored.access(pair['access_token']))
            self.assertIsNotNone(restored.refresh(client['client_id'],pair['refresh_token']))
            restored.revoke(restored.access(pair['access_token'])['grant_id'])
            self.assertIsNone(restored.access(pair['access_token']))


if __name__ == '__main__':
    unittest.main()
