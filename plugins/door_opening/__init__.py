# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'

import json
import time
import web
import datetime
import traceback

from threading import Thread

from ospy import helpers
from ospy.stations import stations
from ospy.scheduler import predicted_schedule, combined_schedule
from ospy.webpages import ProtectedPage
from plugins import PluginOptions, plugin_url, get_runtime
from ospy.log import log, logEM
from ospy.helpers import datetime_string, verify_csrf

from ospy.webpages import showInFooter # Enable plugin to display readings in UI footer


NAME = 'Door Opening'
MENU =  _('Package: Door Opening')
LINK = 'start_page'
MIN_OPEN_TIME = 1
MAX_OPEN_TIME = 3600
runtime = get_runtime()

plugin_options = PluginOptions(
    NAME,
    {
        'open_time': 2,
        'open_output': 0,
        'use_footer': False
    }
)


class PluginSender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._sleep_time = 0
        self.start()

    def update(self):
        self._sleep_time = 0

    def run(self):
        global sender
        try:
            if runtime.stop_event.is_set():
                return
            open_time = normalize_open_time(plugin_options['open_time'])
            sid = normalize_station_index(plugin_options['open_output'])
            if sid is None:
                log.clear(NAME)
                log.error(NAME, _('Selected output is not available.'))
                return

            if door_opening_is_active(sid):
                log.clear(NAME)
                log.info(NAME, _('Door Opening is already running for this output.'))
                return

            log.clear(NAME)
            log.info(NAME, datetime_string() + ' ' + _('Started for {} seconds.').format(open_time))

            start = datetime.datetime.now()
            end = datetime.datetime.now() + datetime.timedelta(seconds=open_time)
            station = stations.get(sid)
            new_schedule = {
                'active': True,
                'program': -1,
                'station': sid,
                'program_name': _('Door Opening'),
                'fixed': True,
                'cut_off': 0,
                'manual': True,
                'blocked': False,
                'start': start,
                'original_start': start,
                'end': end,
                'uid': '%s-%s-%d' % (str(start), "Manual", sid),
                'usage': station.usage
            }
            log.start_run(new_schedule)
            stations.activate(new_schedule['station'])
        except Exception:
            log.error(NAME, _('Door Opening plug-in') + ':\n' + traceback.format_exc())
        finally:
            if sender is self:
                sender = None

sender = None

################################################################################
# Helper functions:                                                            #
################################################################################
def normalize_open_time(value):
    try:
        value = int(value)
    except:
        value = plugin_options['open_time']
    return max(MIN_OPEN_TIME, min(MAX_OPEN_TIME, value))


def normalize_station_index(value):
    try:
        sid = int(value)
        stations.get(sid)
        return sid
    except:
        return None


def door_opening_is_active(sid):
    try:
        for interval in log.active_runs():
            if interval.get('station') == sid and interval.get('program_name') == _('Door Opening'):
                return True
    except Exception:
        pass
    return False


def update_footer():
    if plugin_options['use_footer']:
        door_footer = showInFooter()                        # instantiate class to enable data in footer
        door_footer.button = "door_opening/start"           # button redirect on footer
        door_footer.label = _('Opening Door')               # label on footer
        msg = _('Time {} seconds').format(normalize_open_time(plugin_options['open_time']))
        door_footer.val = msg.encode('utf8').decode('utf8') # value on footer


def start():
    update_footer()


def stop():
    global sender
    if sender is not None and sender.is_alive():
        sender.join(5)
    if sender is not None and not sender.is_alive():
        sender = None


def health():
    """Return configured output and current door-opening activity."""
    sid = normalize_station_index(plugin_options['open_output'])
    worker_alive = sender is not None and sender.is_alive()
    active = sid is not None and door_opening_is_active(sid)
    details = {
        _('Open time'): '{} s'.format(
            normalize_open_time(plugin_options['open_time'])
        ),
        _('Worker thread'): _('Running') if worker_alive else _('Stopped'),
        _('Opening active'): _('Yes') if active else _('No'),
    }
    if sid is None:
        details[_('Selected output')] = _('Not available')
        return {
            'status': 'error',
            'summary': _('Selected output is not available.'),
            'details': details,
        }
    details[_('Selected output')] = '{}: {}'.format(
        sid + 1, stations.get(sid).name
    )
    if worker_alive:
        return {
            'status': 'ok',
            'summary': _('Door opening request is being processed.'),
            'details': details,
        }
    if active:
        return {
            'status': 'ok',
            'summary': _('Door opening output is active.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Door opening is ready.'),
        'details': details,
    }

################################################################################
# Web pages:                                                                   #
################################################################################
class start_page(ProtectedPage):
    """Load an html start page"""

    def GET(self):
        try:
            return self.plugin_render.door_opening(plugin_options, log.events(NAME))
        except:
            log.error(NAME, _('Door Opening plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('door_opening -> start_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            global sender

            qdict = web.input()

            verify_csrf(qdict)

            plugin_options.web_update(qdict)
            plugin_options.__setitem__('open_time', normalize_open_time(plugin_options['open_time']))
            sid = normalize_station_index(plugin_options['open_output'])
            if sid is None:
                log.clear(NAME)
                log.error(NAME, _('Selected output is not available.'))
                raise web.seeother(plugin_url(start_page), True)
            plugin_options.__setitem__('open_output', sid)
            update_footer()

            if sender is not None:
                if sender.is_alive():
                    sender.join(1)
                else:
                    sender = None

            sender = PluginSender()
            runtime.register_thread(sender)
            raise web.seeother(plugin_url(start_page), True)

        except:
            log.error(NAME, _('Door Opening plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('door_opening -> start_page POST')
            return self.core_render.notice('/', msg)

class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.door_opening_help()        
        except:
            log.error(NAME, _('Door Opening plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('door_opening -> help_page GET')
            return self.core_render.notice('/', msg)

class settings_json(ProtectedPage):
    """Returns plugin settings in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            return json.dumps(plugin_options)
        except:
            return {}

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = {}
    return snapshot('door_opening', enabled=True, running=None, state=state,
                    data=dict(select(plugin_options, ('open_output', 'open_time')), test_running=alive(sender)), measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Selected output, opening duration and whether an opening is currently in progress.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
