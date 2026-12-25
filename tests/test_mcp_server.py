"""MCP security, registration and real HTTP protocol regression tests."""
import asyncio
import importlib.util
import json
import logging
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import Mock, patch

PLUGIN = Path(__file__).resolve().parents[1] / 'plugins' / 'mcp_server'
if not PLUGIN.exists():
    PLUGIN = Path(__file__).parent / 'mcp_server'
PACKAGE = '_ospy_mcp_tests'
package = types.ModuleType(PACKAGE)
package.__path__ = [str(PLUGIN)]
sys.modules[PACKAGE] = package


def load(name):
    spec = importlib.util.spec_from_file_location(PACKAGE + '.' + name, PLUGIN / (name + '.py'))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


security = load('security')
try:
    registry = load('registry')
    transport = load('transport')
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    HAVE_MCP = True
except ImportError:
    HAVE_MCP = False


class DependencyCursorTests(unittest.TestCase):
    def test_oauth_rows_keep_polling_and_confirm_deletion(self):
        import shutil
        import subprocess
        node = shutil.which('node')
        if node is None:
            self.skipTest('Node.js is required for the JavaScript DOM regression')
        result = subprocess.run([node, str(Path(__file__).with_name('mcp_settings_dom.cjs')),
                                 str(PLUGIN / 'static/mcp_server.js')], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wait_cursor_is_reserved_for_active_install(self):
        css = (PLUGIN / 'static' / 'mcp_server.css').read_text(encoding='utf-8')
        script = (PLUGIN / 'static' / 'mcp_server.js').read_text(encoding='utf-8')
        page = (PLUGIN / 'templates' / 'mcp_server.html').read_text(encoding='utf-8')
        self.assertIn('button:disabled { opacity: .6; cursor: not-allowed; }', css)
        self.assertIn('#mcpInstallForm[aria-busy=true] #mcpInstallButton:disabled { cursor: wait; }', css)
        self.assertIn("aria-busy=\"$('true' if job['active'] else 'false')\"", page)
        self.assertIn("form.setAttribute('aria-busy', 'false')", script)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'clients.sqlite3'
        self.store = security.Store(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_persistence_rotation_revocation_and_independent_permissions(self):
        cid = self.store.create('Codex')
        token = self.store.clients(True)[0]['token']
        self.assertNotIn('token', self.store.clients()[0])
        self.assertEqual(self.store.authenticate(token)['id'], cid)
        self.assertIsNone(self.store.authenticate('invalid' * 8))
        self.assertFalse(self.store.authorize(cid, 'control'))
        self.store.update(cid, 'permissions', ['configure'])
        self.assertTrue(self.store.authorize(cid, 'configure'))
        self.assertFalse(self.store.authorize(cid, 'read'))
        self.store.update(cid, 'rotate')
        self.assertIsNone(self.store.authenticate(token))
        token = self.store.clients(True)[0]['token']
        self.assertIsNotNone(security.Store(self.path).authenticate(token))
        self.store.update(cid, 'revoke')
        self.assertIsNone(self.store.authenticate(token))
        self.store.update(cid, 'delete')
        self.assertEqual(self.store.clients(), [])

    def test_validation_and_audit_retention(self):
        for name, permissions in [('', ['read']), ('x', ['shell']), ('x', [])]:
            with self.assertRaises(ValueError):
                self.store.create(name, permissions)
        with self.store.connect() as db:
            db.executemany('INSERT INTO audit(time,client,tool,outcome) VALUES(?,?,?,?)',
                           [(0, 'client', 'ospy__status', 'ok')] * 2003)
        self.store.audit('client', 'ospy__status', 'ok')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM audit').fetchone()[0], 2000)
        self.assertEqual(len(self.store.history(9999)), 500)


@unittest.skipUnless(HAVE_MCP, 'Install plugins/mcp_server/requirements.txt')
class RegistryTests(unittest.TestCase):
    def test_schema_permissions_unregistration_and_inactive_owner(self):
        active = {'sensor'}
        tools = registry.Tools(lambda owner: owner in active)
        calls = []
        name = tools.register('sensor', 'read', 'Read a sensor', lambda number: calls.append(number),
            registry.object_schema({'number': {'type': 'integer', 'minimum': 1}}, ['number']))
        for args in ({'number': True}, {'number': 1.0}, {'number': float('nan')},
                     {'number': float('inf')}, {'number': 0}, {'number': 1, 'extra': 2}, {}):
            with self.assertRaises(registry.ToolError):
                tools.execute(name, args, lambda p: True)
        with self.assertRaises(registry.ToolError):
            tools.execute(name, {'number': 1}, lambda p: False)
        self.assertEqual(calls, [])
        tools.execute(name, {'number': 2}, lambda p: True)
        self.assertEqual(calls, [2])
        active.clear()
        self.assertEqual(tools.visible(['read']), [])
        with self.assertRaises(registry.ToolError):
            tools.execute(name, {'number': 3}, lambda p: True)
        tools.unregister('sensor')
        self.assertEqual(tools.entries, {})

    def test_registration_rejects_duplicate_and_remote_schema(self):
        tools = registry.Tools()
        schema = registry.object_schema()
        tools.register('sensor', 'read', 'Read', lambda: {}, schema)
        with self.assertRaises(ValueError):
            tools.register('sensor', 'read', 'Read', lambda: {}, schema)
        with self.assertRaises(ValueError):
            tools.register('sensor', 'unsafe', 'Read', lambda: {},
                registry.object_schema({'x': {'$ref': 'https://example.com/schema'}}))
        schema['properties']['injected'] = {'type': 'string'}
        self.assertNotIn('injected', tools.entries['sensor__read']['schema']['properties'])


class Runtime:
    def start_thread(self, target, name):
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread


@unittest.skipUnless(HAVE_MCP, 'Install plugins/mcp_server/requirements.txt')
class CoreControlTests(unittest.TestCase):
    def setUp(self):
        core = load('core')
        self.adapter = core.Core.__new__(core.Core)
        self.adapter.options = types.SimpleNamespace(scheduler_enabled=True)
        self.adapter.programs = types.SimpleNamespace(run_now_program=object())
        self.adapter.run_once = Mock()
        self.adapter.stations = Mock()
        self.adapter.stations.count.return_value = 4
        self.adapter.log = Mock()

    def test_plugin_snapshot_health_without_provider(self):
        health = {'supported': True, 'status': 'ok'}
        plugins = Mock()
        plugins.running.return_value = ['ups_adj']
        plugins.plugin_manifest.return_value = {}
        plugins.plugin_health.return_value = health
        with patch.dict(sys.modules, {'plugins': plugins}):
            result = self.adapter.plugin_snapshot('ups_adj')
        self.assertEqual(result, {'health': health, 'provider': None,
                                  'provider_status': 'not_supported',
                                  'read_data': None, 'read_status': 'not_registered', 'read_tools': []})
        plugins.plugin_provider_snapshot.assert_not_called()

    def test_plugin_snapshot_provider_success_and_failure_preserve_health(self):
        health = {'status': 'ok'}
        snapshot = {'value': 12}
        plugins = Mock()
        plugins.running.return_value = ['sensor']
        plugins.plugin_manifest.return_value = {'provider': {'contract': 'ospy.provider.v1'}}
        plugins.plugin_health.return_value = health
        plugins.plugin_provider_snapshot.return_value = snapshot
        with patch.dict(sys.modules, {'plugins': plugins}):
            result = self.adapter.plugin_snapshot('sensor')
            self.assertEqual(result, {'health': health, 'provider': snapshot,
                                      'provider_status': 'ok',
                                      'read_data': None, 'read_status': 'not_registered', 'read_tools': []})
            plugins.plugin_provider_snapshot.side_effect = RuntimeError('private diagnostic')
            result = self.adapter.plugin_snapshot('sensor')
            self.assertEqual(result, {'health': health, 'provider': None,
                                      'provider_status': 'error',
                                      'read_data': None, 'read_status': 'not_registered', 'read_tools': []})
            self.assertNotIn('private diagnostic', str(result))
            with self.assertRaisesRegex(registry.ToolError, 'invalid_parameters'):
                self.adapter.plugin_snapshot('stopped')

    def test_plugin_snapshot_reads_only_registered_read_status_without_provider(self):
        plugins = Mock()
        plugins.running.return_value = ['air_temp_humi']
        plugins.plugin_manifest.return_value = {}
        plugins.plugin_health.return_value = {'status': 'ok'}
        tools = registry.Tools()
        self.adapter._registered_tools = tools
        sample = {'readings': [{'probe': 'DS1', 'value': 0, 'unit': 'C'}]}
        tools.register('air_temp_humi', 'status', 'Read cached temperatures', lambda: sample, registry.object_schema())
        change = Mock(side_effect=AssertionError('Never execute changes from a read snapshot'))
        tools.register('air_temp_humi', 'configure', 'Change settings', change, registry.object_schema(), 'configure')
        with patch.dict(sys.modules, {'plugins': plugins}):
            result = self.adapter.plugin_snapshot('air_temp_humi')
        self.assertEqual(result['read_data'], sample)
        self.assertEqual(result['read_status'], 'ok')
        self.assertEqual(result['read_tools'], ['air_temp_humi__status'])
        self.assertEqual(result['provider_status'], 'not_supported')
        change.assert_not_called()
        plugins.get.assert_not_called()

    def test_plugin_snapshot_preserves_health_on_reader_failure(self):
        plugins = Mock()
        plugins.running.return_value = ['sensor']
        plugins.plugin_manifest.return_value = {}
        plugins.plugin_health.return_value = {'status': 'ok'}
        tools = registry.Tools()
        self.adapter._registered_tools = tools
        reader = Mock(side_effect=RuntimeError('private handler exception'))
        tools.register('sensor', 'status', 'Read', reader, registry.object_schema())
        with patch.dict(sys.modules, {'plugins': plugins}):
            result = self.adapter.plugin_snapshot('sensor')
        self.assertEqual(result['health'], {'status': 'ok'})
        self.assertEqual(result['read_status'], 'error')
        self.assertIsNone(result['read_data'])
        self.assertNotIn('private handler exception', str(result))

    def test_plugin_snapshot_does_not_read_inactive_or_control_only_registration(self):
        plugins = Mock()
        plugins.running.return_value = ['sensor']
        plugins.plugin_manifest.return_value = {}
        plugins.plugin_health.return_value = {'status': 'ok'}
        for active, permission in ((False, 'read'), (True, 'control'), (True, 'configure')):
            with self.subTest(active=active, permission=permission):
                reader = Mock()
                tools = registry.Tools(active=lambda owner: active)
                tools.register('sensor', 'status', 'Status', reader, registry.object_schema(), permission)
                self.adapter._registered_tools = tools
                with patch.dict(sys.modules, {'plugins': plugins}):
                    result = self.adapter.plugin_snapshot('sensor')
                self.assertEqual(result['read_status'], 'not_registered')
                reader.assert_not_called()

    def test_station_stop_cancels_pending_and_finishes_only_target(self):
        target = {'station': 1}
        other = {'station': 2}
        self.adapter.log.active_runs.return_value = [target, other]
        result = self.adapter.stop_station(1)
        self.adapter.run_once.cancel.assert_called_once_with(1)
        self.adapter.log.finish_run.assert_called_once_with(target)
        self.adapter.stations.deactivate.assert_called_once_with(1)
        self.assertEqual(result['status'], 'stopped')

    def test_stop_all_disables_scheduler_and_clears_native_state(self):
        outputs = types.SimpleNamespace(relay_output=True)
        with patch.dict(sys.modules, {'ospy': types.SimpleNamespace(outputs=outputs)}):
            self.adapter.stop_all()
        self.assertFalse(self.adapter.options.scheduler_enabled)
        self.assertIsNone(self.adapter.programs.run_now_program)
        self.adapter.run_once.clear.assert_called_once()
        self.adapter.log.finish_run.assert_called_once_with(None)
        self.adapter.stations.clear.assert_called_once()
        self.assertFalse(outputs.relay_output)

    def test_program_disable_stops_only_its_active_intervals(self):
        program = types.SimpleNamespace(enabled=True)
        self.adapter.program = lambda index: program
        self.adapter.api = types.SimpleNamespace(_program_data=lambda p: {'enabled': p.enabled})
        self.adapter.log.active_runs.return_value = [{'program': 2, 'station': 1}, {'program': 3, 'station': 2}]
        self.assertEqual(self.adapter.program_enabled(2, False), {'enabled': False})
        self.adapter.stations.deactivate.assert_called_once_with(1)
        self.adapter.log.finish_run.assert_called_once_with({'program': 2, 'station': 1})


@unittest.skipUnless(HAVE_MCP, 'Install plugins/mcp_server/requirements.txt')
class HttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = security.Store(Path(self.tmp.name) / 'clients.sqlite3')
        self.cid = self.store.create('read client')
        self.token = self.store.clients(True)[0]['token']
        self.tools = registry.Tools()
        self.calls = []
        self.tools.register('ospy', 'status', 'Read status', lambda: {'status': 'ok'}, registry.object_schema())
        self.tools.register('ospy', 'change', 'Change', lambda number: self.calls.append(number),
            registry.object_schema({'number': {'type': 'integer', 'minimum': 1}}, ['number']), 'control')
        self.tools.register('ospy', 'failure', 'Failure', lambda: (_ for _ in ()).throw(ValueError(self.token)),
            registry.object_schema())
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.port = self.sock.getsockname()[1]
        self.sock.close()
        self.url = 'http://127.0.0.1:%s/mcp' % self.port
        self.states = []
        self.worker = transport.Worker(Runtime(), lambda: transport.build_app(self.store, self.tools,
            ['127.0.0.1:%s' % self.port], [], '1.0.0'), '127.0.0.1', self.port, self.states.append)
        deadline = time.monotonic() + 10
        while 'running' not in self.states and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertIn('running', self.states)

    def tearDown(self):
        self.worker.stop()
        self.assertFalse(self.worker.thread.is_alive())
        self.tmp.cleanup()

    def test_authentication_host_origin_and_oversized_body(self):
        with httpx.Client(timeout=5) as client:
            self.assertEqual(client.post(self.url, json={}).status_code, 401)
            headers = {'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json, text/event-stream'}
            self.assertEqual(client.post(self.url, headers=dict(headers, Host='evil.example'), json={}).status_code, 421)
            self.assertEqual(client.post(self.url, headers=dict(headers, Origin='https://evil.example'), json={}).status_code, 403)
            self.assertEqual(client.post(self.url, headers=headers,
                content=b'x' * 65537).status_code, 413)
            self.assertEqual(client.post(self.url + '?token=' + self.token, json={}).status_code, 401)

    def test_real_sdk_initialize_discovery_validation_and_revocation(self):
        messages = []
        class Capture(logging.Handler):
            def emit(self, record):
                messages.append(record.getMessage())
        protocol_logger = logging.getLogger('mcp.server.lowlevel.server')
        capture = Capture()
        protocol_logger.addHandler(capture)
        async def run():
            async with httpx.AsyncClient(headers={'Authorization': 'Bearer ' + self.token}) as client:
                async with streamable_http_client(self.url, http_client=client) as (read, write, _):
                    async with ClientSession(read, write) as session:
                        initialized = await session.initialize()
                        self.assertEqual(initialized.serverInfo.version, '1.0.0')
                        names = [t.name for t in (await session.list_tools()).tools]
                        self.assertNotIn('ospy__change', names)
                        self.assertFalse((await session.call_tool('ospy__status', {})).isError)
                        self.assertTrue((await session.call_tool('ospy__change', {'number': 1})).isError)
                        self.store.update(self.cid, 'permissions', ['read', 'control'])
                        self.assertIn('ospy__change', [t.name for t in (await session.list_tools()).tools])
                        self.assertTrue((await session.call_tool('ospy__change', {'number': True})).isError)
                        self.assertFalse((await session.call_tool('ospy__change', {'number': 3})).isError)
                        failed = await session.call_tool('ospy__failure', {})
                        self.assertTrue(failed.isError)
                        self.assertNotIn(self.token, str(failed))
                        unknown = await session.call_tool(self.token, {})
                        self.assertTrue(unknown.isError)
                        self.assertNotIn(self.token, str(unknown))
                        self.tools.unregister('ospy')
                        self.assertEqual((await session.list_tools()).tools, [])
            self.store.update(self.cid, 'revoke')
            async with httpx.AsyncClient() as client:
                response = await client.post(self.url, headers={'Authorization': 'Bearer ' + self.token}, json={})
                self.assertEqual(response.status_code, 401)
        try:
            asyncio.run(run())
        finally:
            protocol_logger.removeHandler(capture)
        self.assertEqual(self.calls, [3])
        self.assertNotIn(self.token, json.dumps(self.store.history(500)))
        self.assertNotIn(self.token, '\n'.join(messages))

    def test_occupied_port_fails_and_stopped_port_can_restart(self):
        states = []
        occupied = transport.Worker(Runtime(), lambda: transport.build_app(self.store, self.tools,
            ['127.0.0.1:%s' % self.port], [], '1.0.0'), '127.0.0.1', self.port, states.append)
        occupied.thread.join(3)
        self.assertFalse(occupied.thread.is_alive())
        self.assertIn('error', states)
        self.worker.stop()
        states = []
        self.worker = transport.Worker(Runtime(), lambda: transport.build_app(self.store, self.tools,
            ['127.0.0.1:%s' % self.port], [], '1.0.0'), '127.0.0.1', self.port, states.append)
        deadline = time.monotonic() + 3
        while 'running' not in states and time.monotonic() < deadline:
            time.sleep(.02)
        self.assertIn('running', states)


if __name__ == '__main__':
    unittest.main()
