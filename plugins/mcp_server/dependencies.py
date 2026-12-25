"""Bounded background pip installation with redacted administrator progress."""
from collections import deque
import codecs
import importlib
import os
import re
import subprocess
import sys
import tempfile
import threading
import time

try:
    from builtins import _
except ImportError:
    from gettext import gettext as _


def redact_output(text):
    text = re.sub(r'(?i)(https?://)[^\s/@]+@', r'\1[redacted]@', str(text))
    text = re.sub(r'(?i)([?&](?:access_token|token|key|api[_-]?key|password|secret|signature|sig|auth|credential|client_secret)=)[^&\s]+', r'\1[redacted]', text)
    text = re.sub(r'(?i)(authorization\s*[:=]\s*)(?:\S+\s+)?\S+', r'\1[redacted]', text)
    text = re.sub(r'(?i)bearer\s+\S+', 'Bearer [redacted]', text)
    text = re.sub(r'(?i)((?:password|passwd|token|secret|api[_-]?key)\s*[:=]\s*)[^\s,;]+', r'\1[redacted]', text)
    return text


class DependencyInstaller:
    MAX_OUTPUT_BYTES = 2 * 1024 * 1024
    MAX_LINES = 200

    def __init__(self, runtime, requirements, missing, report, redact=lambda value: value,
                 popen=None, timeout=300):
        self.runtime, self.requirements = runtime, tuple(requirements)
        self.missing, self.report, self.redact = missing, report, redact
        self.popen, self.timeout = popen or subprocess.Popen, timeout
        self.lock = threading.RLock()
        self.cancel = threading.Event()
        self.thread = None
        self.lines = deque(maxlen=self.MAX_LINES)
        self.phase = 'idle'
        self.message = _('No dependency installation has been started.')
        self.started = self.finished = 0
        self.returncode = None

    def _append(self, text):
        # Redact outside the state lock: the application's redactor may read
        # its credential store and must not invert locks with UI snapshots.
        try:
            safe = self.redact(redact_output(text))
        except Exception:
            safe = _('An installer output line could not be sanitized and was omitted.')
        safe = ''.join(c for c in str(safe) if c in '\t' or ord(c) >= 32)[:2048]
        if safe.strip():
            with self.lock:
                self.lines.append(safe)

    def snapshot(self):
        with self.lock:
            return dict(phase=self.phase, message=self.message, output=list(self.lines),
                        started=self.started, finished=self.finished, returncode=self.returncode,
                        active=self.phase == 'installing' or self.is_alive())

    def is_alive(self):
        return self.thread is not None and self.thread.is_alive()

    def join(self, timeout=None):
        if self.thread is not None:
            self.thread.join(timeout)

    def start(self):
        with self.lock:
            if self.is_alive():
                raise ValueError('installation_busy')
            self.cancel.clear()
            self.lines.clear()
            self.phase = 'installing'
            self.message = _('Installing dependencies in the OSPy Python environment...')
            self.started, self.finished, self.returncode = time.time(), 0, None
            self.thread = self.runtime.start_thread(self._run, name='OSPy MCP dependency install')

    def stop(self):
        self.cancel.set()
        self.join(10)
        if self.is_alive():
            raise RuntimeError('installer_still_running')

    @staticmethod
    def _terminate(process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(3)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(3)

    def _finish(self, phase, message):
        self._append(message)
        with self.lock:
            self.phase, self.message, self.finished = phase, message, time.time()
        self.report({'succeeded': 'installed', 'failed': 'install_failed',
                     'cancelled': 'install_cancelled'}[phase])

    def _run(self):
        process = None
        self.report('installing')
        self._append(_('Python executable: {}').format(sys.executable))
        self._append(_('Installing required packages: {}').format(', '.join(self.requirements)))
        try:
            # Separate read/write handles avoid a reader thread blocked in a
            # pipe and allow bounded polling/cancellation on Windows and Linux.
            # The raw log exists only in this private temporary directory.
            with tempfile.TemporaryDirectory(prefix='ospy-mcp-install-') as directory:
                path = os.path.join(directory, 'output.log')
                fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                with os.fdopen(fd, 'wb', buffering=0) as writer, open(path, 'rb') as reader:
                    env = dict(os.environ, PYTHONUNBUFFERED='1', PIP_NO_COLOR='1', PIP_PROGRESS_BAR='off')
                    process = self.popen([sys.executable, '-m', 'pip', 'install',
                        '--no-input', '--disable-pip-version-check', *self.requirements],
                        stdin=subprocess.DEVNULL, stdout=writer, stderr=subprocess.STDOUT,
                        env=env, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                    try:
                        decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')
                        pending = ''
                        discarding = False
                        def drain(final=False):
                            nonlocal pending, discarding
                            if os.fstat(reader.fileno()).st_size > self.MAX_OUTPUT_BYTES:
                                raise ValueError('output_limit')
                            while True:
                                chunk = reader.read(65536)
                                if not chunk:
                                    break
                                pending += decoder.decode(chunk)
                                while '\n' in pending:
                                    line, pending = pending.split('\n', 1)
                                    if not discarding:
                                        self._append(line.rstrip('\r'))
                                    discarding = False
                                if len(pending) > 8192:
                                    pending = ''
                                    discarding = True
                                    self._append(_('An oversized installer output line was omitted.'))
                            if final:
                                pending += decoder.decode(b'', final=True)
                                if pending and not discarding:
                                    self._append(pending.rstrip('\r'))
                        deadline = time.monotonic() + self.timeout
                        while process.poll() is None:
                            drain()
                            if self.cancel.wait(.15):
                                self._terminate(process)
                                drain(final=True)
                                self._finish('cancelled', _('Dependency installation was cancelled.'))
                                return
                            if time.monotonic() > deadline:
                                self._terminate(process)
                                drain(final=True)
                                self._finish('failed', _('Dependency installation timed out.'))
                                return
                        drain(final=True)
                        with self.lock:
                            self.returncode = process.returncode
                    finally:
                        self._terminate(process)
            importlib.invalidate_caches()
            if process.returncode == 0 and not self.missing():
                self._finish('succeeded', _('Dependencies installed. Restart OSPy before using the MCP server.'))
            else:
                output = '\n'.join(self.snapshot()['output']).lower()
                if 'externally-managed-environment' in output or 'externally managed' in output:
                    message = _("System Python is externally managed. Run the OSPy installer and choose Prepare or repair the existing OSPy virtual environment. Then return here to install this plugin's dependencies.")
                elif 'no module named pip' in output:
                    message = _('pip is missing from the OSPy Python environment. Install pip in the service virtual environment.')
                elif 'permission denied' in output or 'access is denied' in output:
                    message = _('The OSPy Python environment is not writable. Check the service virtual environment permissions.')
                else:
                    message = _('Dependency installation failed. Review the output and the OSPy service Python environment.')
                self._finish('failed', message)
        except Exception as error:
            if process is not None:
                self._terminate(process)
            if isinstance(error, ValueError) and str(error) == 'output_limit':
                message = _('Dependency installation stopped because its output exceeded the allowed size.')
            else:
                self._append(str(error))
                message = _('Could not complete dependency installation. Review the output and the OSPy service Python environment.')
            self._finish('failed', message)
