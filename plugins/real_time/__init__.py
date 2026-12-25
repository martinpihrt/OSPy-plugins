# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'
# This plugin use library rtc_DS1307

import subprocess
import datetime
import socket
import struct
import time

from . import rtc_DS1307

from threading import Thread, Lock

import traceback
import json

import web
from ospy.log import log
from ospy.webpages import ProtectedPage
from ospy.helpers import datetime_string, verify_csrf
from plugins import PluginOptions, plugin_url, get_runtime


NAME = 'Real Time and NTP time'
MENU =  _('Package: Real Time and NTP time')
LINK = 'settings_page'
NTP_TIMEOUT = 3.0

plugin_options = PluginOptions(
    NAME,
    {
        'enabled': False,
        'use_ntp': True,
        'ntp_server':     '0.cz.pool.ntp.org',   # Primary
        'ntp_server_two': 'tak.cesnet.cz',       # Secondary
        'ntp_port': 123
    })
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_cycle': 0,
    'last_ntp_time': None,
    'last_rtc_time': None,
    'last_error': 0,
    'last_error_message': '',
}


################################################################################
# Main function loop:                                                          #
################################################################################
class RealTimeChecker(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

        self._sleep_time = 0
        self.start()
        runtime.register_thread(self)

    def stop(self):
        self._stop_event.set()

    def update(self):
        self._sleep_time = 0

    def _sleep(self, secs):
        self._sleep_time = secs
        while self._sleep_time > 0 and not self._stop_event.is_set():
            time.sleep(1)
            self._sleep_time -= 1

    def run(self):
        dis_text = True
        while not self._stop_event.is_set():
            rtc_time = None
            ntp_time = None
            self._sleep(2)

            try:
                if plugin_options['enabled']:
                    ds1307 = None
                    log.clear(NAME)
                    dis_text = True
                    log.info(NAME, _('Local time') + ': ' + datetime_string())
                    try:                                                                 # try use library rtc_DS1307
                       ds1307 = try_io(lambda: rtc_DS1307.rtc_DS1307(1))
                    except:
                       log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())

                    if plugin_options['use_ntp']:
                       ntp_time = read_ntp_time()

                    if ds1307 is not None:
                       try:
                          rtc_time = try_io(lambda:ds1307.read_datetime())                          # try read RTC time from DS1307
                          log.info(NAME, _('RTC time') + ': ' + str(rtc_time))
                       except:
                          log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())

                    if ntp_time is not None and rtc_time is not None and ntp_time != rtc_time:   # try save NTP time to RTC DS1307 if NTP!=RTC
                       try:
                          log.info(NAME, _('Saving NTP time to RTC time.'))
                          try_io(lambda: ds1307.write_datetime(ntp_time))
                          rtc_time = try_io(lambda: ds1307.read_datetime())
                          log.info(NAME, _('RTC time is now') + ': ' + str(rtc_time))
                       except:
                          log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())

                    if ntp_time is not None and abs((ntp_time - datetime.datetime.now()).total_seconds()) > 1:           # try sync local time from NTP time if NTP!=local time
                       try:
                          log.info(NAME, _('Saving NTP time to local system time.'))
                          subprocess.call(['sudo', 'date', '-s', ntp_time.strftime('%Y/%m/%d %H:%M:%S')]) # Sets system time (Requires root, obviously)
                       except:
                          log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())
                    else:                                                                 # try sync local time from RTC time
                       try: 
                          if rtc_time is not None: 
                             log.info(NAME, _('Read RTC time and save to local system time.')) 
                             # example for set time:
                             # date -s hh:mm:ss
                             # date 021415232015 (Sun Feb 14 15:23:31 PST 2015)
                             # date --set='20150125 09:17:00'

                             set_time = rtc_time.strftime('%Y%m%d ') + rtc_time.strftime('%H:%M:%S')
                             subprocess.call(['sudo', 'date', '--set=' + set_time])

                       except:
                          log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())

                    with health_lock:
                        health_state['last_cycle'] = time.time()
                        health_state['last_ntp_time'] = ntp_time
                        health_state['last_rtc_time'] = rtc_time
                        health_state['last_error_message'] = ''
                    log.info(NAME, _('Waiting one hour for the next update.'))
                    self._sleep(3600)

                else:
                    if dis_text:
                        log.clear(NAME)
                        log.info(NAME, _('Plug-in is disabled.'))
                        dis_text = False

            except Exception:
                message = traceback.format_exc().splitlines()[-1]
                with health_lock:
                    health_state['last_error'] = time.time()
                    health_state['last_error_message'] = message
                log.error(NAME, _('Real Time plug-in') + ':\n' + traceback.format_exc())
                self._sleep(60)


checker = None


################################################################################
# Helper functions:                                                            #
################################################################################
def try_io(call, tries=10):
    assert tries > 0
    error = None
    result = None

    while tries:
        try:
            result = call()
        except IOError as e:
            error = e
            tries -= 1
        else:
            break

    if not tries:
        raise error

    return result


def read_ntp_time():
    for index, server in enumerate((plugin_options['ntp_server'], plugin_options['ntp_server_two'])):
        if not server:
            continue
        try:
            ntp_time = getNTPtime(server)
            if ntp_time is not None:
                log.info(NAME, _('NTP time') + ': ' + str(server) + ': ' + str(ntp_time))
                return ntp_time
        except (socket.timeout, socket.gaierror, OSError, ValueError) as e:
            if index == 0 and plugin_options['ntp_server_two']:
                log.info(NAME, _('Primary NTP server has fault, now trying secondary NTP server.'))
            else:
                log.info(NAME, _('NTP time is not available') + ': ' + str(e))
    return None


def getNTPtime(server_address):
    """Return NTP time as datetime"""
    buf = 1024
    REF_TIME_1970 = 2208988800  # Reference time (in seconds since 1900-01-01 00:00:00)
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.settimeout(NTP_TIMEOUT)
    try:
        data = b'\x1b' + 47 * b'\0'
        client.sendto(data, (server_address, int(plugin_options['ntp_port'])))
        data, address = client.recvfrom(buf)
        if data:
            t = struct.unpack('!12I', data)[10]
            t -= REF_TIME_1970
            return datetime.datetime.strptime(time.ctime(t), "%a %b %d %H:%M:%S %Y")
    finally:
        client.close()

    return None

    
def start():
    global checker
    if checker is None:
        checker = RealTimeChecker()


def stop():
    global checker
    if checker is not None:
        checker.stop()
        checker.join(15)
        if checker.is_alive():
            log.error(NAME, _('The plug-in worker did not stop within the timeout.'))
        else:
            checker = None


def health():
    """Return RTC, NTP and worker state for diagnostics."""
    with health_lock:
        state = dict(health_state)
    worker_running = checker is not None and checker.is_alive()
    details = {
        _('Worker thread'): _('Running') if worker_running else _('Stopped'),
        _('Time synchronization enabled'): _('Yes') if plugin_options['enabled'] else _('No'),
        _('NTP enabled'): _('Yes') if plugin_options['use_ntp'] else _('No'),
        _('Primary NTP server'): plugin_options['ntp_server'] or _('Not configured'),
        _('Secondary NTP server'): plugin_options['ntp_server_two'] or _('Not configured'),
        _('Last NTP time'): (
            str(state['last_ntp_time']) if state['last_ntp_time'] else _('Not available')
        ),
        _('Last RTC time'): (
            str(state['last_rtc_time']) if state['last_rtc_time'] else _('Not available')
        ),
        _('Last successful synchronization cycle'): (
            datetime_string(time.localtime(state['last_cycle']))
            if state['last_cycle'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not worker_running:
        return {
            'status': 'error',
            'summary': _('Real Time worker is not running.'),
            'details': details,
        }
    if state['last_error'] and state['last_error'] >= state['last_cycle']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if not plugin_options['enabled']:
        return {
            'status': 'unknown',
            'summary': _('Time synchronization is disabled.'),
            'details': details,
        }
    if not state['last_cycle']:
        return {
            'status': 'unknown',
            'summary': _('Real Time is waiting for its first synchronization cycle.'),
            'details': details,
        }
    if plugin_options['use_ntp'] and state['last_ntp_time'] is None:
        return {
            'status': 'warning',
            'summary': _('NTP time is not available.'),
            'details': details,
        }
    if state['last_rtc_time'] is None:
        return {
            'status': 'warning',
            'summary': _('RTC time is not available.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Real Time synchronization is responding.'),
        'details': details,
    }


def mobile_status():
    result = health()
    with health_lock:
        updated = health_state.get('last_cycle', 0)
    return {
        'status': result.get('status', 'unknown'),
        'title': _('Real Time and NTP time'),
        'summary': result.get('summary', ''),
        'updated': datetime_string(time.localtime(updated)) if updated else '',
    }


def mobile_cards(**_kwargs):
    with health_lock:
        state = dict(health_state)
    return [{
        'id': 'synchronization',
        'title': _('Time synchronization'),
        'metrics': [
            {'id': 'ospy_time', 'label': _('OSPy time'), 'value': datetime_string(), 'unit': ''},
            {'id': 'last_sync', 'label': _('Last successful synchronization cycle'),
             'value': datetime_string(time.localtime(state['last_cycle'])) if state['last_cycle'] else _('Not available'), 'unit': ''},
            {'id': 'ntp_time', 'label': _('Last NTP time'),
             'value': str(state['last_ntp_time']) if state['last_ntp_time'] else _('Not available'), 'unit': ''},
            {'id': 'rtc_time', 'label': _('Last RTC time'),
             'value': str(state['last_rtc_time']) if state['last_rtc_time'] else _('Not available'), 'unit': ''},
        ],
        'series': [],
    }]

################################################################################
# Web pages:                                                                   #
################################################################################
class settings_page(ProtectedPage):
    """Load an html page for entering real time adjustments"""

    def GET(self):
        return self.plugin_render.real_time(plugin_options, '\n'.join(log.events(NAME)))

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        plugin_options.web_update(qdict)
        if checker is not None:
            checker.update()
        raise web.seeother(plugin_url(settings_page), True)

class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        return self.plugin_render.real_time_help()

class settings_json(ProtectedPage):
    """Returns plugin settings in JSON format"""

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
    state = state_copy(health_state, ('last_cycle', 'last_ntp_time', 'last_rtc_time', 'last_error'), health_lock)
    return snapshot('real_time', enabled=plugin_options.get('enabled', False), running=alive(checker), state=state,
                    data=select(state, ('last_ntp_time', 'last_rtc_time')), measured=True, max_age=86400,
                    units={})


def mcp_register(register):
    register(name='status', description='Last cached NTP/RTC readings and synchronization/error timestamps; does not query NTP or set the clock.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
