# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'
# this plugins print debug info from ./data/events.log 

from ospy.webpages import ProtectedPage
from ospy import log
from ospy import helpers
from ospy.helpers import datetime_string, verify_csrf
from ospy.options import options

from plugins import plugin_url
from plugins import PluginOptions
import web
import os
import json
import mimetypes
import re

try:
    from html import escape as html_escape
except ImportError:
    from cgi import escape as html_escape


NAME = 'System Debug Information'
MENU =  _('Package: System Debug Information')
LINK = 'status_page'

debug_options = PluginOptions(
    NAME,
    {
        "log_records": 500
    }
)


################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    pass


def stop():
    pass


def health():
    """Return debug-log configuration and file availability."""
    log_exists = os.path.isfile(log.EVENT_FILE)
    details = {
        _('Debug logging'): _('Enabled') if options.debug_log else _('Disabled'),
        _('Log file'): os.path.abspath(log.EVENT_FILE),
    }
    if log_exists:
        try:
            details[_('Log file size')] = '{} B'.format(
                os.path.getsize(log.EVENT_FILE)
            )
        except OSError:
            log_exists = False
    if not options.debug_log:
        return {
            'status': 'unknown',
            'summary': _('Debug logging is disabled.'),
            'details': details,
        }
    if not log_exists:
        return {
            'status': 'warning',
            'summary': _('Debug log file is not available yet.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Debug log file is available.'),
        'details': details,
    }


def mobile_status():
    result = health()
    return {'status': result.get('status', 'unknown'),
            'title': _('System Debug Information'),
            'summary': result.get('summary', ''),
            'updated': datetime_string()}


def mobile_cards(**_kwargs):
    result = health()
    hidden = (_('Log file'),)
    metrics = [
        {'id': 'debug_{}'.format(index), 'label': label,
         'value': value, 'unit': ''}
        for index, (label, value) in enumerate(result.get('details', {}).items())
        if label not in hidden
    ]
    return [{'id': 'debug_status', 'kind': 'metrics',
             'title': _('Debug log'), 'metrics': metrics}]

def tail(f, lines=20):
    total_lines_wanted = lines

    BLOCK_SIZE = 1024
    f.seek(0, 2)
    block_end_byte = f.tell()
    lines_to_go = total_lines_wanted+1
    block_number = -1
    blocks = [] # blocks of size BLOCK_SIZE, in reverse order starting
                # from the end of the file
    while lines_to_go > 0 and block_end_byte > 0:
        if (block_end_byte - BLOCK_SIZE > 0):
            # read the last block we haven't yet read
            f.seek(block_number*BLOCK_SIZE, 2)
            blocks.append(f.read(BLOCK_SIZE))
        else:
            # file too small, start from begining
            f.seek(0,0)
            # only read what was not read
            blocks.append(f.read(block_end_byte))
        lines_found = blocks[-1].count(b'\n') 
        lines_to_go -= lines_found
        block_end_byte -= BLOCK_SIZE
        block_number -= 1
    all_read_text = (b''.join(reversed(blocks))).decode('utf-8')
    return all_read_text.splitlines()[-total_lines_wanted:]

def get_overview():
    """Returns the info data as a list of lines."""
    result = []    
    max_res = int(debug_options['log_records'])
    try:
        with open(log.EVENT_FILE, 'rb') as fh:
            result = tail(fh, max_res) 
           
    except Exception:
        pass
        #import traceback
        #result = traceback.format_exc().split('\n')
        result.append(_('Error: Log file missing. Enable it in system options.'))

    return result


def format_log_overview(lines):
    """Return escaped log lines with the level/module block highlighted."""
    formatted = []
    pattern = re.compile(r'(\[(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)[^\]]*\])')

    for line in lines:
        escaped = html_escape(line)

        def replace(match):
            badge = match.group(1)
            level = match.group(2).lower()
            if level == 'warn':
                level = 'warning'
            return '<span class="log-level log-{}">{}</span>'.format(level, badge)

        formatted.append(pattern.sub(replace, escaped, count=1))

    return '\n'.join(formatted)

def read_log():
    """Read log from json file."""
    try:                
        logf = open(log.EVENT_FILE,"r")
        return logf.read()

    except IOError:
        return []

################################################################################
# Web pages:                                                                   #
################################################################################
class status_page(ProtectedPage):
    """Load an html page"""

    def GET(self):
        qdict = web.input()
        delete = helpers.get_input(qdict, 'delete', False, lambda x: True)
        if delete:
            verify_csrf(qdict)
            try:
                os.remove(log.EVENT_FILE)
            except Exception:
                pass
            raise web.seeother(plugin_url(status_page), True)

        return self.plugin_render.system_debug(debug_options, format_log_overview(get_overview()))


class settings_page(ProtectedPage):
    """Save an html page for entering."""

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        debug_options.web_update(qdict)
        raise web.seeother(plugin_url(status_page), True)


class log_page(ProtectedPage):
    """Return log."""

    def GET(self):
        result = ''
        try:
            result = json.dumps(read_log())
        except Exception:
            pass
            result = _('Error: Log file missing. Enable it in system options.')

        content = mimetypes.guess_type(log.EVENT_FILE)[0]
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-type', content)  
        web.header('Content-Disposition', 'attachment; filename=debuglog.txt')
        return result

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = {}
    return snapshot('system_debug', enabled=True, running=None, state=state,
                    data={'debug_logging_enabled': bool(options.debug_log)}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Technical-debug logging enabled flag; no log-file contents.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
