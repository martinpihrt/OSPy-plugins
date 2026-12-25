"""Exercise every explicit MCP adapter without importing hardware entry points."""
import ast
import asyncio
from contextlib import ExitStack
import copy
import importlib.util
import json
from pathlib import Path
import platform
import sys
from threading import Lock, RLock
import time
import types
import unittest
from unittest.mock import patch

import test_mcp_server as base

ROOT = Path(__file__).resolve().parents[1]
PLUGINS = ROOT / 'plugins'
readonly = base.load('readonly')
WORKERS = ('sender', 'checker', 'worker', 'safety_worker', 'email_sender',
           'plugin_sender', 'remote_sender', 'pcf_sender', 'pressure_sender',
           'water_sender', 'lcd_sender', 'sms_sender', 'queue_thread', 'msg_sender',
           'ups_sender', 'wind_sender', '_worker')


class Options(dict):
    temp_unit = 'C'
    output_count = 8
    debug_log = False

    def __setitem__(self, key, value):
        raise AssertionError('MCP must not persist configuration')


class Worker:
    status = {}
    devices = []
    current = {}
    zone_temperatures = {}
    zone_state = {}
    heating_water_temperature = None
    heating_water_state = 'unavailable'
    sunrise = '06:00'
    sunset = '18:00'
    _request_failures = {}
    thread = None

    def is_alive(self):
        return True


def literal(node):
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == '_':
        return literal(node.args[0])
    if isinstance(node, ast.Dict):
        return {literal(k): literal(v) for k, v in zip(node.keys, node.values) if k is not None}
    if isinstance(node, ast.List):
        return [literal(v) for v in node.elts]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mult):
        first = literal(node.left)
        count = literal(node.right)
        return first * (count or 8) if isinstance(first, list) else None
    if isinstance(node, ast.Attribute) and node.attr == 'output_count':
        return 8
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError):
        return None


def namespace(owner, active=False):
    source = PLUGINS / owner / '__init__.py'
    tree = ast.parse(source.read_text(encoding='utf-8-sig'))
    package_name = '_all_mcp_' + owner
    package = types.ModuleType(package_name)
    package.__path__ = [str(source.parent)]
    sys.modules[package_name] = package
    ns = dict(__package__=package_name, __name__=package_name, time=time, time_=time,
              platform=platform, automatic_shutdown_enabled=lambda: False,
              to_decimal=float, outputs=types.SimpleNamespace(relay_output=False),
              stations=types.SimpleNamespace(get=lambda: []))
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if not isinstance(target, ast.Name):
                continue
            name = target.id
            if isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name):
                if node.value.func.id == 'PluginOptions':
                    ns[name] = Options(literal(node.value.args[1]) or {})
                    continue
                if node.value.func.id in ('Lock', 'RLock'):
                    ns[name] = RLock()
                    continue
            value = literal(node.value)
            if value is not None or isinstance(node.value, ast.Constant):
                ns[name] = value
    ns.setdefault('options', Options())
    # Poison values outside each adapter's explicit public field set.
    for name in ('health_state', '_health_state', 'live_state', 'scan_data', '_state'):
        if isinstance(ns.get(name), dict):
            ns[name].update(password='private-password', token='private-token')
    for name in WORKERS:
        if name in ns:
            ns[name] = Worker() if active else None
    if active:
        for name in ('health_state', '_health_state'):
            for key in ns.get(name, {}):
                if key.startswith('last_') and key not in ('last_error', 'last_error_message'):
                    ns[name][key] = 1000
    funcs = [node for node in tree.body if isinstance(node, ast.FunctionDef)
             and node.name.startswith('mcp_')]
    assert {'mcp_status', 'mcp_register'} <= {n.name for n in funcs}, owner
    exec(compile(ast.Module(body=funcs, type_ignores=[]), str(source), 'exec'), ns)
    return ns


class AllPluginReadTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.stack.enter_context(patch.dict(sys.modules, {'plugins.mcp_server.readonly': readonly}))
        self.stack.enter_context(patch.object(readonly.time, 'time', return_value=1000))
        self.stack.enter_context(patch.object(readonly, 'cached_sources', return_value={'ospy_sensors': []}))

    def tearDown(self):
        self.stack.close()

    def test_every_official_plugin_registers_only_explicit_read_tools(self):
        owners = sorted(path.parent.name for path in PLUGINS.glob('*/plugin.json'))
        self.assertEqual(len(owners), 66)
        for owner in owners:
            for active in (False, True):
                with self.subTest(owner=owner, active=active):
                    ns = namespace(owner, active)
                    entries = []
                    ns['mcp_register'](lambda **entry: entries.append(entry))
                    self.assertIn('status', {entry['name'] for entry in entries})
                    for entry in entries:
                        self.assertEqual(entry['permission'], 'read')
                        self.assertEqual(entry['schema']['properties'], {})
                        self.assertFalse(entry['schema']['additionalProperties'])
                        before = copy.deepcopy({key: dict(value) for key, value in ns.items()
                                               if isinstance(value, Options)})
                        result = entry['handler']()
                        encoded = json.dumps(result, allow_nan=False)
                        self.assertNotIn('private-password', encoded)
                        self.assertNotIn('private-token', encoded)
                        self.assertEqual(before, {key: dict(value) for key, value in ns.items()
                                                 if isinstance(value, Options)})

    def test_all_six_ds_channels_have_an_independent_discoverable_command(self):
        ns = namespace('air_temp_humi', True)
        dict.update(ns['plugin_options'], enabled=True, ds_enabled=True,
                    **{'ds%d_enabled' % i: True for i in range(6)})
        ns['DS18B20_LAST_VALID'] = [-5, 0, 12, 23, 45, 80]
        ns['DS18B20_LAST_VALID_TS'] = [999] * 6
        readings = ns['mcp_ds18b20']()['readings']
        self.assertEqual([item['value'] for item in readings], [-5, 0, 12, 23, 45, 80])
        self.assertEqual([item['probe'] for item in readings], ['DS%d' % i for i in range(1, 7)])
        self.assertTrue(all(item['measurement_valid'] for item in readings))
        ns['DS18B20_LAST_VALID_TS'][2] = 900
        self.assertIsNone(ns['mcp_ds18b20']()['readings'][2]['value'])

    def test_nested_shelly_and_energy_samples_have_individual_validity(self):
        ns = namespace('shelly_cloud_integrator', True)
        dict.update(ns['plugin_options'], sensor_id=['ht'], use_sensor=[True])
        ns['sender'].devices = [dict(id='ht', temperature=[0, 5, 10, 15, 20], online=True,
                                     mcp_observed_at=999, password='private-password')]
        data = ns['mcp_device_values']()[0]
        self.assertEqual(data['data']['temperature'], [0, 5, 10, 15, 20])
        ns['sender']._request_failures = {'ht': 1}
        self.assertIsNone(ns['mcp_device_values']()[0]['data'])
        ns = namespace('energy_meter', True)
        ns['worker'].status = {'meters': {'main': dict(online=False, power_w=0, updated=999)}}
        self.assertIsNone(ns['mcp_meter_values']()[0]['data'])

    def test_tank_channel_errors_do_not_invalidate_another_channel(self):
        ns = namespace('current_loop_tanks_monitor', True)
        dict.update(ns['plugin_options'], en_tank1=True, en_tank2=True)
        ns['tanks']['channel_error'] = [False, True, False, False]
        ns['tanks']['io_error'] = True
        ns['tanks']['mcp_samples'] = [dict(observed=999, levelCm=12, volumeLiter=20,
                                         levelPercent=30, voltage=1.5)] * 4
        result = ns['mcp_tank_values'](ns['health_state'])
        self.assertEqual(result[0]['data']['levelCm'], 12)
        self.assertIsNone(result[1]['data'])

    def test_real_tank_sampling_path_publishes_successful_channels_without_mcp_polling(self):
        ns = namespace('current_loop_tanks_monitor', True)
        tree = ast.parse((PLUGINS / 'current_loop_tanks_monitor/__init__.py').read_text(encoding='utf-8'))
        get_data = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'get_data')
        exec(compile(ast.Module(body=[get_data], type_ignores=[]), '<tank-worker>', 'exec'), ns)
        reads = []
        def read_adc(bus, index):
            reads.append(index)
            if index == 1:
                raise IOError('Simulated second channel failure')
            return 1.0
        dict.update(ns['plugin_options'], **{'en_tank%d' % i: True for i in range(1, 5)})
        ns['tanks'].update({key: [0] * 4 for key in ('voltage', 'levelPercent', 'levelCm', 'volumeLiter')})
        ns.update(smbus=types.SimpleNamespace(SMBus=lambda number: types.SimpleNamespace(close=lambda: None)),
                  get_rpi_revision=lambda: 2, tank_requires_measurement=lambda index: True,
                  try_io=lambda operation: operation(), read_adc=read_adc,
                  voltage_to_level=lambda *args: 25, level_to_cm=lambda percent, height: 100,
                  record_measurement_error=lambda message: None,
                  record_measurement_success=lambda: None, write_status=lambda message: None,
                  _=lambda message: message)
        ns['get_data']()
        result = ns['mcp_status']()['data']['tanks']
        self.assertEqual([item['measurement_valid'] for item in result], [True, False, True, True])
        self.assertEqual(result[0]['data']['levelCm'], 100)
        self.assertEqual(reads, [0, 1, 2, 3])
        ns['mcp_status']()
        self.assertEqual(reads, [0, 1, 2, 3])

    def test_shelly_publication_records_utc_time_and_preserves_a_complete_old_snapshot(self):
        ns = namespace('shelly_cloud_integrator', True)
        tree = ast.parse((PLUGINS / 'shelly_cloud_integrator/__init__.py').read_text(encoding='utf-8'))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'update_or_add_device')
        exec(compile(ast.Module(body=[function], type_ignores=[]), '<shelly-worker>', 'exec'), ns)
        old = dict(id='ht', temperature=[1], humidity=[40])
        ns['sender'].devices = [old]
        ns['update_or_add_device'](ns['sender'], dict(id='ht', temperature=[2], humidity=[50]))
        self.assertEqual(old, dict(id='ht', temperature=[1], humidity=[40]))
        self.assertEqual(ns['sender'].devices[0]['mcp_observed_at'], 1000)
        self.assertEqual(ns['sender'].devices[0]['temperature'], [2])

    def test_stale_future_nonfinite_and_never_sampled_values_are_not_current(self):
        for observed in (None, 0, 1, 1001, float('nan'), float('inf'), 10 ** 400):
            with self.subTest(observed=observed):
                result = readonly.snapshot('test', measured=True, observed=observed,
                                           data={'value': 0, 'nonfinite': float('nan')})
                self.assertFalse(result['measurement_valid'])
                self.assertIsNone(result['data'])
                json.dumps(result, allow_nan=False)

    def test_bounds_and_unknown_objects_do_not_call_repr_or_return_credentials(self):
        class Secret:
            def __str__(self):
                raise AssertionError('Must not stringify unknown runtime objects')
        value = readonly.clean({'password': 'private-password', 'object': Secret(),
                                'readings': [float('inf')] * 1000,
                                'url': 'https://user:password@example.org/'})
        self.assertNotIn('password', value)
        self.assertIsNone(value['object'])
        self.assertIsNone(value['url'])
        self.assertEqual(len(value['readings']), readonly.MAX_ITEMS)


@unittest.skipUnless(base.HAVE_MCP, 'Install MCP dependencies')
class AllPluginWireTests(unittest.TestCase):
    setUp = base.HttpTests.setUp
    tearDown = base.HttpTests.tearDown

    def test_every_registered_adapter_is_discovered_and_read_on_real_mcp_http(self):
        expected = set()
        with patch.dict(sys.modules, {'plugins.mcp_server.readonly': readonly}), \
                patch.object(readonly, 'cached_sources', return_value={'ospy_sensors': []}):
            for manifest in sorted(PLUGINS.glob('*/plugin.json')):
                owner = manifest.parent.name
                ns = namespace(owner)
                def register(_owner=owner, **entry):
                    expected.add(self.tools.register(_owner, **entry))
                ns['mcp_register'](register)

            owners = [manifest.parent.name for manifest in sorted(PLUGINS.glob('*/plugin.json'))]
            core = base.load('core')
            adapter = core.Core.__new__(core.Core)
            adapter._registered_tools = self.tools
            self.tools.register('ospy', 'plugin_snapshot', 'Read registered plugin data', adapter.plugin_snapshot,
                                base.registry.object_schema({'plugin': {'type': 'string'}}, ('plugin',)))
            fake_plugins = types.SimpleNamespace(running=lambda: owners,
                plugin_health=lambda owner: {'status': 'ok'}, plugin_manifest=lambda owner: {})

            async def run():
                async with base.httpx.AsyncClient(headers={'Authorization': 'Bearer ' + self.token}) as client:
                    async with base.streamable_http_client(self.url, http_client=client) as (read, write, _):
                        async with base.ClientSession(read, write) as session:
                            await session.initialize()
                            names = {tool.name for tool in (await session.list_tools()).tools}
                            self.assertLessEqual(expected, names)
                            self.assertEqual(len(expected), 67)
                            for name in sorted(expected):
                                response = await session.call_tool(name, {})
                                self.assertFalse(response.isError, name)
                                json.loads(response.content[0].text)
                            for owner in owners:
                                response = await session.call_tool('ospy__plugin_snapshot', {'plugin': owner})
                                self.assertFalse(response.isError, owner)
                                result = json.loads(response.content[0].text)
                                self.assertEqual(result['read_status'], 'ok', owner)
                                self.assertIn(owner + '__status', result['read_tools'])
                                self.assertIsInstance(result['read_data'], dict, owner)
                            self.tools.unregister('air_temp_humi')
                            self.assertNotIn('air_temp_humi__ds18b20',
                                             {tool.name for tool in (await session.list_tools()).tools})
            with patch.dict(sys.modules, {'plugins': fake_plugins}):
                asyncio.run(run())
