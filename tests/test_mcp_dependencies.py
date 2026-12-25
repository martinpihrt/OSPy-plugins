"""Dependency installation progress without running pip or changing packages."""
import importlib.util
from pathlib import Path
import threading
import unittest

PLUGIN = Path(__file__).resolve().parents[1] / 'plugins/mcp_server/dependencies.py'
if not PLUGIN.exists():
    PLUGIN = Path(__file__).parent / 'mcp_ui/dependencies.py'
spec = importlib.util.spec_from_file_location('mcp_dependency_installer_tests', PLUGIN)
dependencies = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dependencies)


class Runtime:
    def start_thread(self, target, name):
        thread = threading.Thread(target=target, name=name, daemon=True)
        thread.start()
        return thread


class Process:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.terminated = False
    def poll(self):
        return self.returncode
    def terminate(self):
        self.terminated = True
        self.returncode = -15
    def kill(self):
        self.returncode = -9
    def wait(self, timeout=None):
        return self.returncode


class DependencyInstallerTests(unittest.TestCase):
    def make_installer(self, output=b'', returncode=0, **kwargs):
        self.commands = []
        self.reports = []
        self.process = Process(returncode)
        def popen(command, **options):
            self.commands.append((command, options))
            options['stdout'].write(output)
            return self.process
        return dependencies.DependencyInstaller(Runtime(), ('mcp>=1.30,<2',),
            lambda: [], self.reports.append, popen=popen, **kwargs)

    def finish(self, installer):
        installer.start()
        installer.join(3)
        self.assertFalse(installer.is_alive())
        return installer.snapshot()

    def test_output_is_captured_redacted_and_command_is_fixed(self):
        installer = self.make_installer(b'Collecting mcp\nhttps://user:private-password@example.org/simple?token=private-token\nAuthorization: Bearer private-bearer\nSuccessfully installed mcp\n')
        state = self.finish(installer)
        self.assertEqual(state['phase'], 'succeeded')
        text = '\n'.join(state['output'])
        self.assertIn('Collecting mcp', text)
        self.assertIn('Successfully installed mcp', text)
        for secret in ('private-password', 'private-token', 'private-bearer'):
            self.assertNotIn(secret, text)
        command, options = self.commands[0]
        self.assertEqual(command[1:4], ['-m', 'pip', 'install'])
        self.assertEqual(command[-1], 'mcp>=1.30,<2')
        self.assertNotIn('shell', options)
        self.assertNotIn('--break-system-packages', command)
        self.assertEqual(self.reports, ['installing', 'installed'])

    def test_externally_managed_python_has_an_actionable_failure(self):
        state = self.finish(self.make_installer(b'error: externally-managed-environment\nThis environment is externally managed\n', 1))
        self.assertEqual(state['phase'], 'failed')
        self.assertEqual(state['returncode'], 1)
        self.assertEqual(state['message'], dependencies._("System Python is externally managed. Run the OSPy installer and choose Prepare or repair the existing OSPy virtual environment. Then return here to install this plugin's dependencies."))
        self.assertIn('externally-managed-environment', '\n'.join(state['output']))

    def test_missing_pip_error_is_visible(self):
        state = self.finish(self.make_installer(b'python: No module named pip\n', 1))
        self.assertEqual(state['phase'], 'failed')
        self.assertEqual(state['message'], dependencies._('pip is missing from the OSPy Python environment. Install pip in the service virtual environment.'))

    def test_line_retention_is_bounded(self):
        payload = ''.join('progress-%d\n' % i for i in range(250)).encode()
        state = self.finish(self.make_installer(payload))
        self.assertEqual(len(state['output']), 200)
        self.assertNotIn('progress-0', state['output'])
        self.assertIn('progress-249', state['output'])

    def test_oversized_raw_output_fails_closed(self):
        installer = self.make_installer(b'x' * 1024)
        installer.MAX_OUTPUT_BYTES = 100
        state = self.finish(installer)
        self.assertEqual(state['phase'], 'failed')
        self.assertEqual(state['message'], dependencies._('Dependency installation stopped because its output exceeded the allowed size.'))

    def test_cancellation_and_duplicate_start_do_not_spawn_another_process(self):
        installer = self.make_installer(b'Started\n', returncode=None)
        installer.start()
        with self.assertRaises(ValueError):
            installer.start()
        installer.stop()
        self.assertFalse(installer.is_alive())
        self.assertEqual(installer.snapshot()['phase'], 'cancelled')
        self.assertEqual(len(self.commands), 1)
        self.assertTrue(self.process.terminated)

    def test_timeout_stops_the_process(self):
        installer = self.make_installer(b'Waiting\n', returncode=None, timeout=.01)
        state = self.finish(installer)
        self.assertTrue(self.process.terminated)
        self.assertEqual(state['phase'], 'failed')
        self.assertEqual(state['message'], dependencies._('Dependency installation timed out.'))


if __name__ == '__main__':
    unittest.main()
