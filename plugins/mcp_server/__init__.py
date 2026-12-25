# -*- coding: utf-8 -*-
"""OSPy MCP Server: local plugin lifecycle, administrator UI and discovery."""
import importlib
import importlib.metadata
import ipaddress
import json
import os
import re
import threading
from urllib.parse import urlsplit

import web
import plugins
from plugins import PluginOptions, get_runtime, plugin_url
from ospy.helpers import verify_csrf
from ospy.log import log
from ospy.options import OPTIONS_FILE
from ospy.webpages import WebPage, ProtectedPage, showInFooter, clear_plugin_runtime_data

from .security import Store
from .dependencies import DependencyInstaller

NAME = 'MCP Server'
MENU = _('Package: MCP Server')
LINK = 'settings_page'
VERSION = '1.1.9'
REQUIREMENTS = ('mcp>=1.30,<2', 'uvicorn>=0.35,<1', 'jsonschema>=4.23,<5')
plugin_options = PluginOptions(NAME, {
    'enabled': False, 'use_footer': True, 'bind': '127.0.0.1', 'port': 8765, 'maximum_seconds': 600,
    'allowed_hosts': '127.0.0.1:8765,localhost:8765,[::1]:8765', 'allowed_origins': '',
    'oauth_enabled': False, 'oauth_resource': '',
})
runtime = get_runtime('mcp_server')
_lock = threading.RLock()
_worker = None
_store = None
_tools = None
_owners = {}
_state = 'disabled'
_installer = None
_oauth = None


def store():
    global _store
    with _lock:
        if _store is None:
            data_root = os.path.dirname(os.path.dirname(os.path.abspath(OPTIONS_FILE)))
            _store = Store(os.path.join(data_root, 'mcp', 'mcp.sqlite3'))
        return _store


def get_oauth_provider():
    global _oauth
    if (not plugin_options['oauth_enabled'] or missing_dependencies()
            or importlib.util.find_spec('ospy.mcp_bridge') is None):
        return None
    from .oauth_ui import checked_resource, owner_state
    try:
        resource = checked_resource(plugin_options['oauth_resource'])
    except ValueError:
        return None
    with _lock:
        if _oauth is None or _oauth.store.resource != resource:
            from .oauth_store import OAuthStore
            from .oauth_provider import Provider
            consent_url = resource[:-4] + '/mcp_authorize'
            _oauth = Provider(OAuthStore(store(), resource, owner_state), consent_url)
        return _oauth


def missing_dependencies():
    result = []
    for package, minimum, maximum in (('mcp', (1, 30), (2,)),
                                      ('uvicorn', (0, 35), (1,)),
                                      ('jsonschema', (4, 23), (5,))):
        try:
            version = tuple(int(p) for p in importlib.metadata.version(package).split('.')[:2])
            if not minimum <= version < maximum:
                result.append(package)
        except (importlib.metadata.PackageNotFoundError, ValueError):
            result.append(package)
    return result


def normalize_settings(q):
    bind = str(q.get('bind', '127.0.0.1')).strip()
    try:
        ipaddress.ip_address(bind)
        port = int(q.get('port', 8765))
        seconds = int(q.get('maximum_seconds', 600))
    except ValueError:
        raise ValueError('invalid_network_settings') from None
    if not 1024 <= port <= 65535 or not 1 <= seconds <= 59999:
        raise ValueError('invalid_limits')
    hosts = [v.strip().lower() for v in str(q.get('allowed_hosts', '')).split(',') if v.strip()]
    origins = [v.strip() for v in str(q.get('allowed_origins', '')).split(',') if v.strip()]
    if not hosts or len(hosts) > 20 or len(origins) > 20:
        raise ValueError('invalid_allowlist')
    for host in hosts:
        parsed = urlsplit('//' + host)
        if (not parsed.hostname or parsed.username or parsed.password or parsed.path or parsed.query or
                parsed.fragment or '*' in host or any(c.isspace() for c in host)):
            raise ValueError('invalid_host')
        _ = parsed.port
    for origin in origins:
        parsed = urlsplit(origin)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or
                parsed.path or parsed.query or parsed.fragment or '*' in origin):
            raise ValueError('invalid_origin')
        _ = parsed.port
    oauth_enabled = q.get('oauth_enabled') == 'on'
    resource = str(q.get('oauth_resource', '')).strip()
    if oauth_enabled:
        from .oauth_ui import checked_resource, current_admin
        if (importlib.util.find_spec('ospy.mcp_bridge') is None or not current_admin()
                or missing_dependencies()):
            raise ValueError('oauth_requires_secure_core_login')
        resource = checked_resource(resource)
        public_host = urlsplit(resource).netloc.lower()
        if public_host not in hosts:
            raise ValueError('oauth_host_not_allowed')
    return dict(oauth_enabled=oauth_enabled, oauth_resource=resource,
                enabled=q.get('enabled') == 'on', use_footer=q.get('use_footer') == 'on',
                bind=bind, port=port,
                maximum_seconds=seconds, allowed_hosts=','.join(hosts), allowed_origins=','.join(origins))


_secret_key = re.compile(r'password|passwd|secret|token|credential|authorization|api.?key|private.?key|cookie', re.I)


def sanitize(value):
    # Explicit serializers are the first protection; additionally redact known
    # credentials and credential-like assignments in free-text diagnostics.
    from ospy.options import options
    secrets = [c['token'] for c in store().clients(reveal=True)]
    def collect(item):
        if isinstance(item, dict):
            for key, child in list(item.items()):
                if _secret_key.search(str(key)) and isinstance(child, str) and len(child) >= 4:
                    secrets.append(child)
                elif isinstance(child, (dict, list)):
                    collect(child)
        elif isinstance(item, list):
            for child in item:
                collect(child)
    collect(getattr(options, '_values', {}))
    def clean(item, depth=0):
        if depth > 20:
            return '[truncated]'
        if isinstance(item, dict):
            return {str(k): '[redacted]' if _secret_key.search(str(k)) else clean(v, depth+1)
                    for k, v in list(item.items())[:2000]}
        if isinstance(item, (list, tuple)):
            return [clean(v, depth+1) for v in item[:2000]]
        if isinstance(item, str):
            for secret in secrets:
                item = item.replace(secret, '[redacted]')
            item = re.sub(r'(?i)bearer\s+\S+', 'Bearer [redacted]', item)
            item = re.sub(r'(?i)(password|passwd|token|secret|api[_-]?key)(\s*[:=]\s*)[^\s,;]+',
                          r'\1\2[redacted]', item)
            return item[:16000]
        if item is None or isinstance(item, (int, float, bool)):
            return item
        return clean(str(item), depth+1)
    return clean(value)


def owner_active(owner):
    if owner == 'ospy':
        return True
    try:
        return owner in plugins.running() and _owners.get(owner) is plugins.get(owner)
    except Exception:
        return False


def tools():
    global _tools
    with _lock:
        if _tools is None:
            from .registry import Tools
            from .core import Core
            candidate = Tools(owner_active)
            Core(lambda: plugin_options['maximum_seconds'], VERSION).register(candidate, sanitize)
            _tools = candidate
        return _tools


def register_tool(owner, name, description, handler, schema, permission='read'):
    """Trusted installed Python plugins only. This is not a remote MCP tool."""
    import inspect
    if not callable(handler) or inspect.iscoroutinefunction(handler):
        raise ValueError('handlers_must_be_synchronous')
    if owner == 'ospy' or owner not in plugins.running():
        raise ValueError('owner_must_be_running_plugin')
    with _lock:
        _owners[owner] = plugins.get(owner)
        return tools().register(owner, name, description,
            lambda **kwargs: sanitize(handler(**kwargs)), schema, permission)


def unregister_tools(owner):
    with _lock:
        if _tools is not None:
            _tools.unregister(owner)
        _owners.pop(owner, None)


def discover():
    with _lock:
        for owner in list(_owners):
            if not owner_active(owner):
                unregister_tools(owner)
        for owner in plugins.running():
            if owner in _owners:
                continue
            module = plugins.get(owner)
            hook = getattr(module, 'mcp_register', None)
            if callable(hook):
                _owners[owner] = module
                try:
                    def register(name, description, handler, schema, permission='read', _owner=owner):
                        return register_tool(_owner, name, description, handler, schema, permission)
                    hook(register)
                except Exception:
                    unregister_tools(owner)
                    # Do not log plugin exception strings or arguments.
                    log.warning(NAME, _('MCP tool registration failed.'))


def state_text(state):
    return {'running': _('Running'), 'disabled': _('Disabled'),
            'starting': _('Starting'), 'error': _('MCP server failed; check dependencies and listen address.'),
            'missing_dependencies': _('MCP dependencies are missing.'),
            'installing': _('Installing dependencies'), 'installed': _('Dependencies installed; restart OSPy.'),
            'install_failed': _('Dependency installation failed. Review the installation output.'),
            'install_cancelled': _('Dependency installation was cancelled.')}.get(state, state)


def update_footer():
    with _lock:
        if plugin_options['use_footer']:
            showInFooter(_('MCP Server'), state_text(_state), button='mcp_server/settings')
        else:
            clear_plugin_runtime_data('mcp_server')


def report(state):
    global _state
    with _lock:
        _state = state
        update_footer()
    text = state_text(state)
    if state in ('error', 'install_failed'):
        log.error(NAME, text)


def start():
    global _worker
    with _lock:
        if _worker is not None or not plugin_options['enabled']:
            update_footer()
            return
        if missing_dependencies():
            report('missing_dependencies')
            return
        from .transport import Worker, build_app
        report('starting')
        try:
            _worker = Worker(runtime, lambda: build_app(store(), tools(),
                plugin_options['allowed_hosts'].split(','),
                [o for o in plugin_options['allowed_origins'].split(',') if o], VERSION, discover, oauth=get_oauth_provider()),
                plugin_options['bind'], plugin_options['port'], report)
        except Exception:
            report('error')


def stop():
    global _worker, _tools
    # Join without the registration lock: a finishing request may need it.
    worker = _worker
    if worker is not None:
        worker.stop()
    if _installer is not None:
        _installer.stop()
    with _lock:
        _worker = None
        _tools = None
        _owners.clear()
    report('disabled')


def installation_report(state):
    report(state)
    if state in ('installed', 'install_failed', 'install_cancelled'):
        try:
            store().audit('administrator', 'install',
                {'installed': 'ok', 'install_failed': 'failed', 'install_cancelled': 'cancelled'}[state])
        except Exception:
            log.error(NAME, _('The dependency installation audit could not be saved.'))


def install_dependencies():
    global _installer
    with _lock:
        if _worker is not None:
            raise ValueError('stop_server_before_install')
        if _installer is not None and _installer.is_alive():
            raise ValueError('installation_busy')
        store().audit('administrator', 'install', 'requested')
        _installer = DependencyInstaller(runtime, REQUIREMENTS, missing_dependencies,
                                        installation_report, redact=sanitize)
        _installer.start()


def public_state():
    result = health()
    missing = missing_dependencies()
    result.update(message=state_text(result['details']['state']),
        listener='{}:{}/mcp'.format(plugin_options['bind'], plugin_options['port']),
        client_count=len(store().clients()), missing=missing,
        listener_present=_worker is not None,
        installation=_installer.snapshot() if _installer is not None else {
            'phase': 'idle' if missing else 'ready', 'active': False, 'output': [], 'started': 0, 'finished': 0,
            'returncode': None, 'message': _('No dependency installation has been started.') if missing else _('Ready')})
    return result


def health():
    from ospy import version
    state = _state
    if _worker is not None and not _worker.thread.is_alive():
        state = 'error'
    return {'status': 'ok' if state in ('running', 'disabled', 'installed') else 'warning',
            'summary': _('MCP Server') + ': ' + state_text(state),
            'details': {'version': VERSION, 'ospy_version': version.ver_str, 'state': state,
                        'missing_dependencies': ', '.join(missing_dependencies())}}


class AdminPage(ProtectedPage):
    def __init__(self):
        super().__init__()
        from ospy import server
        if server.session.get('category') != 'admin':
            raise web.forbidden()
        web.header('Cache-Control', 'no-store')
        web.header('Referrer-Policy', 'no-referrer')


class settings_page(AdminPage):
    def GET(self):
        return self.render()

    def render(self, message=''):
        return self.plugin_render.mcp_server(plugin_options, store().clients(reveal=True),
            store().history(), public_state(), message, missing_dependencies(), VERSION,
            get_oauth_provider())

    def POST(self):
        q = web.input()
        verify_csrf(q)
        try:
            action = q.get('action', 'save')
            if action == 'save':
                settings = normalize_settings(q)
                restart = any(plugin_options[key] != value for key, value in settings.items()
                              if key != 'use_footer')
                if restart:
                    stop()
                for key, value in settings.items():
                    plugin_options[key] = value
                if restart:
                    start()
                else:
                    update_footer()
            elif action == 'create':
                store().create(q.get('name', ''), [p for p in ('read', 'control', 'configure') if q.get(p) == 'on'])
            elif action in ('revoke', 'rotate', 'permissions', 'delete'):
                store().update(q.get('client', ''), action,
                    [p for p in ('read', 'control', 'configure') if q.get(p) == 'on'])
            elif action in ('oauth_revoke', 'oauth_delete_grant', 'oauth_delete_client', 'oauth_permissions'):
                provider = get_oauth_provider()
                from .oauth_ui import current_admin
                if provider is None or not current_admin():
                    raise ValueError('oauth_unavailable')
                if action == 'oauth_revoke':
                    provider.store.revoke(q.get('grant', ''))
                elif action == 'oauth_delete_grant':
                    provider.store.delete_grant(q.get('grant', ''))
                elif action == 'oauth_permissions':
                    provider.store.request_permissions(q.get('grant', ''),
                        [p for p in ('read', 'control', 'configure') if q.get(p) == 'on'])
                else:
                    provider.store.delete_client(q.get('client', ''))
            elif action == 'install':
                install_dependencies()
            else:
                raise ValueError('invalid_action')
            if action != 'install':
                store().audit('administrator', 'client_' + action if action in ('create', 'revoke', 'rotate', 'permissions', 'delete') else action, 'ok')
        except Exception:
            return self.render(_('The action failed. Check the supplied values and server status.'))
        raise web.seeother(plugin_url(settings_page), True)


class status_json(AdminPage):
    def GET(self):
        web.header('Content-Type', 'application/json; charset=utf-8')
        return json.dumps(public_state(), ensure_ascii=False, allow_nan=False)


class install_json(AdminPage):
    def POST(self):
        q = web.input()
        verify_csrf(q)
        web.header('Content-Type', 'application/json; charset=utf-8')
        try:
            install_dependencies()
        except ValueError as error:
            web.ctx.status = '409 Conflict'
            message = (_('A dependency installation is already running.')
                       if str(error) == 'installation_busy' else
                       _('Stop the MCP listener before installing dependencies.'))
            return json.dumps({'error': message}, ensure_ascii=False)
        except Exception:
            web.ctx.status = '500 Internal Server Error'
            return json.dumps({'error': _('Could not start dependency installation. Check the service Python environment and audit storage.')}, ensure_ascii=False)
        web.ctx.status = '202 Accepted'
        return json.dumps(public_state(), ensure_ascii=False, allow_nan=False)


class help_page(AdminPage):
    def GET(self):
        return self.plugin_render.mcp_server_help()


class consent_page(WebPage):
    def GET(self):
        from .oauth_ui import consent
        import sys
        return consent(self, sys.modules[__name__])

    def POST(self):
        from .oauth_ui import consent
        import sys
        return consent(self, sys.modules[__name__], post=True)

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = {}
    return snapshot('mcp_server', enabled=plugin_options.get('enabled', False), running=alive(_worker.thread) if _worker is not None else False, state=state,
                    data={'listener_state': _state, 'oauth_enabled': plugin_options.get('oauth_enabled'), 'registered_plugins': sorted(_owners)}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Listener state, OAuth-enabled flag and IDs of plugins with registered MCP tools; no clients, credentials or audit contents.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
