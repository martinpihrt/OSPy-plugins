import ast
import json
import unittest
from pathlib import Path
from threading import Lock
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / 'plugins' / 'ups_adj'
SOURCE_PATH = PLUGIN / '__init__.py'


def _source_tree():
    return ast.parse(SOURCE_PATH.read_text(encoding='utf-8'))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def _call_name(call):
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return ''


class UPSMonitorTests(unittest.TestCase):
    def _mcp_namespace(self):
        tree = _source_tree()
        module = ast.Module(body=[_function(tree, name) for name in (
            'automatic_shutdown_enabled', 'mcp_status', 'mcp_register')], type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {
            'time': SimpleNamespace(time=lambda: 1000),
            'health_lock': Lock(),
            'health_state': {'last_check': 998, 'last_error': 0, 'power_fault': False},
            'ups_options': {'ups': True, 'time': 60, 'shutdown_enabled': True},
            'ups_sender': SimpleNamespace(is_alive=lambda: True, status={'countdown_remaining': 123}),
        }
        exec(compile(module, str(SOURCE_PATH), 'exec'), namespace)
        return namespace

    def test_mcp_registration_and_cached_mains_status(self):
        ns = self._mcp_namespace()
        entries = []
        ns['mcp_register'](lambda **kwargs: entries.append(kwargs))
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry['name'], 'status')
        self.assertEqual(entry['permission'], 'read')
        self.assertFalse(entry['schema']['additionalProperties'])
        result = entry['handler']()
        self.assertEqual(result['power_line'], 'ok')
        self.assertIs(result['power_fault'], False)
        self.assertIsNone(result['shutdown_countdown_seconds'])
        ns['health_state']['power_fault'] = True
        result = entry['handler']()
        self.assertEqual(result['power_line'], 'fault')
        self.assertEqual(result['shutdown_countdown_seconds'], 123)
        self.assertEqual(result['last_check_age_seconds'], 2)
        self.assertEqual(result['shutdown_delay_minutes'], 60)
        json.dumps(result, allow_nan=False)

    def test_mcp_never_claims_mains_ok_when_unobserved_or_stale(self):
        for case in ('no_check', 'stale', 'future_check', 'error', 'disabled', 'stopped'):
            with self.subTest(case=case):
                ns = self._mcp_namespace()
                if case == 'no_check':
                    ns['health_state']['last_check'] = 0
                elif case == 'stale':
                    ns['health_state']['last_check'] = 900
                elif case == 'future_check':
                    ns['health_state']['last_check'] = 1010
                elif case == 'error':
                    ns['health_state']['last_error'] = 999
                elif case == 'disabled':
                    ns['ups_options']['ups'] = False
                else:
                    ns['ups_sender'] = None
                result = ns['mcp_status']()
                self.assertFalse(result['measurement_valid'])
                self.assertIsNone(result['power_fault'])
                self.assertEqual(result['power_line'], 'unknown')
                self.assertIsNone(result['shutdown_countdown_seconds'])

    def test_shutdown_setting_is_backward_compatible_and_exposed_as_switch(self):
        tree = _source_tree()
        helper = _function(tree, 'automatic_shutdown_enabled')
        module = ast.Module(body=[helper], type_ignores=[])
        ast.fix_missing_locations(module)
        namespace = {}
        exec(compile(module, str(SOURCE_PATH), 'exec'), namespace)

        enabled = namespace['automatic_shutdown_enabled']
        self.assertIs(enabled({}), True)
        self.assertIs(enabled({'shutdown_enabled': True}), True)
        self.assertIs(enabled({'shutdown_enabled': False}), False)

        template = (PLUGIN / 'templates' / 'ups_adj.html').read_text(encoding='utf-8')
        self.assertIn("name='shutdown_enabled' type='checkbox'", template)
        self.assertIn("plugin_options.get('shutdown_enabled', True)", template)

    def test_system_and_ups_shutdown_are_guarded_by_the_new_setting(self):
        tree = _source_tree()
        run = _function(tree, 'run')
        shutdown_calls = [
            node for node in ast.walk(run)
            if isinstance(node, ast.Call) and _call_name(node) == '_perform_shutdown'
        ]
        self.assertEqual(len(shutdown_calls), 1)

        guarded = [
            node for node in ast.walk(run)
            if isinstance(node, ast.If)
            and isinstance(node.test, ast.Name)
            and node.test.id == 'shutdown_enabled'
            and any(call is shutdown_calls[0] for call in ast.walk(node))
        ]
        self.assertEqual(len(guarded), 1)

        shutdown = _function(tree, '_perform_shutdown')
        calls = [_call_name(node) for node in ast.walk(shutdown) if isinstance(node, ast.Call)]
        self.assertIn('poweroff', calls)
        self.assertIn('output', calls)

    def test_monitor_only_mode_has_accurate_status_and_documentation(self):
        source = SOURCE_PATH.read_text(encoding='utf-8')
        self.assertIn('automatic system shutdown is disabled and monitoring continues', source)
        self.assertIn("_('Automatic system shutdown')", source)

        help_text = (PLUGIN / 'templates' / 'ups_adj_help.html').read_text(encoding='utf-8')
        readme = (PLUGIN / 'README.md').read_text(encoding='utf-8')
        self.assertIn('without shutting down OSPy', help_text)
        self.assertIn('without shutting down OSPy', readme)

        manifest = json.loads((PLUGIN / 'plugin.json').read_text(encoding='utf-8'))
        self.assertGreaterEqual(tuple(map(int, manifest['version'].split('.'))), (1, 0, 6))


if __name__ == '__main__':
    unittest.main()
