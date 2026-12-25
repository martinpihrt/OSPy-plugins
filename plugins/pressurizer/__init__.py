# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt' # www.pihrt.com

# System imports
import datetime
import time
from threading import Thread, Lock
import traceback
import json
import web

# Local imports
from ospy.log import log
from ospy.options import options, rain_blocks
from ospy.scheduler import predicted_schedule
from ospy.stations import stations
from ospy.inputs import inputs
from ospy.outputs import outputs
from ospy.webpages import ProtectedPage
from ospy.helpers import datetime_string, verify_csrf
from plugins import PluginOptions, plugin_url, get_runtime

from blinker import signal

pressurizer_master_relay_on = signal('pressurizer_master_relay_on')   # send signal relay on for others in OSPy system
pressurizer_master_relay_off = signal('pressurizer_master_relay_off') # send signal relay off for others in OSPy system


NAME = 'Pressurizer'
MENU =  _('Package: Pressurizer')
LINK = 'settings_page'
MAIN_LOOP_SLEEP = 2
DISABLED_LOG_INTERVAL = 300
ERROR_LOG_THROTTLE = 300

plugin_options = PluginOptions(
    NAME,
    {
        'enabled': False,               # default is OFF
        'ignore_manual': False,         # default is OFF (ignore manual mode - pressurezing even when in manual mode)
        'ignore_rain': False,           # default is OFF (pressurezing even when is rain detected)
        'ignore_rain_delay': False,     # default is OFF (pressurezing even when is rain delay detected)
        'ignore_stations': [],          # used selected stations
        'pre_time': 20,                 # how many seconds before turning on station has turning on master station 0-999s
        'run_time': 5,                  # for what time will turn on the master station (5 sec) 0-999s
        'mm':       60,                 # How long after the relay is activated wait for another stations (in order not to activate the pressurizer before each switch is stations on) 0-999 min
        'ss':       0,                  # 0-59 sec                  
        'relay': False,                 # activated master relay?
    })

_last_error_log = {}
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_cycle': 0,
    'last_activation': 0,
    'relay_active': False,
    'last_error': 0,
    'last_error_message': '',
}


def log_pressurizer_problem(key, message):
    now = time.time()
    last = _last_error_log.get(key, 0)
    if now - last >= ERROR_LOG_THROTTLE:
        _last_error_log[key] = now
        log.error(NAME, message)


def selected_station_ids():
    result = []
    for station in plugin_options['ignore_stations']:
        try:
            result.append(int(station))
        except Exception:
            pass
    return result


################################################################################
# Main function loop:                                                          #
################################################################################
class Checker(Thread):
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
        log.clear(NAME)
        if not plugin_options['enabled']:
            log.info(NAME, _('Pressurizer is disabled.'))
        else:
            log.info(NAME, _('Pressurizer is enabled.'))

        start_master = False                      # for master station ON/OFF  
        pressurizer_master_relay_off.send()       # send signal relay off from this plugin
        last_disabled_log = 0
        master_warning_logged = False
        while not self._stop_event.is_set():
            try: 
                if plugin_options['enabled'] and options.scheduler_enabled:     # plugin is enabled and scheduler is enabled
                    current_time  = datetime.datetime.now()
                    user_pre_time = current_time + datetime.timedelta(seconds=int(plugin_options['pre_time']))
                    check_start   = current_time - datetime.timedelta(days=1)
                    check_end     = current_time + datetime.timedelta(days=1)

                    schedule = predicted_schedule(check_start, check_end)

                    if plugin_options['ignore_manual']:
                        manu = False
                    else:
                        manu = options.manual_mode
                    if plugin_options['ignore_rain']:
                        rblock = False
                    else:
                        rblock = rain_blocks.block_end() > datetime.datetime.now()
                    if plugin_options['ignore_rain_delay']:
                        rsensed = False
                    else:
                        rsensed = inputs.rain_sensed()

                    start_master = False
                    if stations.master is None:
                        if not master_warning_logged:
                            log.clear(NAME)
                            log.info(NAME, datetime_string() + ' ' + _('This plugin requires setting master station to enabled. Setup this in options! And also enable the relay as master station in options!'))
                            master_warning_logged = True
                        self._sleep(10)
                        continue
                    master_warning_logged = False

                    active_station_ids = selected_station_ids()
                    for entry in schedule:
                        if entry['start'] <= user_pre_time < entry['end']:                       # is possible program in this interval?
                           if not manu and not rblock and not rsensed and not entry['blocked']:  # is not blocked and not ignored rain?
                                for ignore_stations in active_station_ids:        # selected stations for skipping
                                    if entry['station'] == ignore_stations:                      # is this station in selected stations?
                                        if stations.master is not None:
                                            log.clear(NAME)
                                            log.info(NAME, datetime_string() + ' ' + _('Is time for pump running...'))
                                            start_master = True

                    if start_master:  # is time for run relay
                        pname = _('Pressurizer plug-in')
                        program_name = "%s " % pname.encode("utf-8", errors="ignore").decode("utf-8") # program name

                        sname = 0 

                        for station in stations.get():
                            if station.is_master:
                                sname = station.index                                 # master pump index

                        pend = current_time + datetime.timedelta(seconds=int(plugin_options['run_time']))

                        _entry = {
                            'active': None,
                            'program': -1,
                            'program_name': program_name,
                            'fixed': True,
                            'cut_off': 0,
                            'manual': True,
                            'blocked': False,
                            'start': datetime.datetime.now(),
                            'original_start': datetime.datetime.now(),
                            'end': pend,
                            'uid': '%s-%s-%d' % (datetime.datetime.now(), str(program_name), sname),
                            'usage': 2.0,
                            'station': sname
                        }


                        if plugin_options['relay']:  
                            pressurizer_master_relay_on.send()                  # send signal relay on from this plugin
                            self._sleep(0.5) 
                            outputs.relay_output = True                         # activate relay
                            with health_lock:
                                health_state['relay_active'] = True
                                health_state['last_activation'] = time.time()
                            log.info(NAME,  _('Activating relay.')) 
                            log.start_run(_entry) 
 
                            wait_for_run = plugin_options['run_time']           # pump run time
                            if wait_for_run > plugin_options['pre_time']:       # is not run time > pre run time?
                                wait_for_run = plugin_options['pre_time']       # scheduller tick is 1 second 

                            log.info(NAME, datetime_string() + ' ' + _('Waiting') + ' ' + str(wait_for_run)  + ' ' +  _('second.')) 
                            self._sleep(int(wait_for_run))                      # waiting on run time
  
                            pressurizer_master_relay_off.send()                 # send signal relay off from this plugin
                            self._sleep(0.5)
                            outputs.relay_output = False                        # deactivate relay 
                            with health_lock:
                                health_state['relay_active'] = False
                            log.info(NAME, _('Deactivating relay.')) 
                            log.finish_run(_entry)

                            log.info(NAME, datetime_string() + ' ' + _('Ready.'))
                            start_master = False 

                            seconds = int(plugin_options['mm'] or 0) * 60 + int(plugin_options['ss'] or 0) # (mm:ss)
                            log.info(NAME, datetime_string() + ' ' + _('Waiting') + ' ' + str(seconds)  + ' ' +  _('second.')) 
                            self._sleep(seconds) # How long after the relay is activated wait for another stations 

                    else:
                        self._sleep(MAIN_LOOP_SLEEP)

                else:
                    if time.time() - last_disabled_log >= DISABLED_LOG_INTERVAL:
                        last_disabled_log = time.time()
                        if not options.scheduler_enabled:
                            log.clear(NAME)
                            log.info(NAME, datetime_string() + ' ' + _('Scheduler is disabled or plugin is disabled.'))
                        else:
                            log.clear(NAME)
                            log.info(NAME, _('Pressurizer is disabled.'))

                    self._sleep(5)

                self._sleep(1)
                with health_lock:
                    health_state['last_cycle'] = time.time()
                    health_state['last_error_message'] = ''

            except Exception:
                message = traceback.format_exc().splitlines()[-1]
                with health_lock:
                    health_state['last_error'] = time.time()
                    health_state['last_error_message'] = message
                log_pressurizer_problem('run_loop', _('Pressurizer plug-in') + ': ' + message)
                self._sleep(60)


checker = None


################################################################################
# Helper functions:                                                            #
################################################################################
  
def start():
    global checker
    if checker is None:
        checker = Checker()


def stop():
    global checker
    if checker is not None:
        checker.stop()
        checker.join(15)
        if checker.is_alive():
            log.error(NAME, _('The plug-in worker did not stop within the timeout.'))
        else:
            checker = None
    try:
        pressurizer_master_relay_off.send()
        outputs.relay_output = False
        with health_lock:
            health_state['relay_active'] = False
    except Exception:
        log_pressurizer_problem('stop_relay', _('Pressurizer plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


def health():
    """Return scheduler, relay activation and worker state."""
    with health_lock:
        state = dict(health_state)
    worker_running = checker is not None and checker.is_alive()
    details = {
        _('Worker thread'): _('Running') if worker_running else _('Stopped'),
        _('Pressurizer enabled'): _('Yes') if plugin_options['enabled'] else _('No'),
        _('Scheduler enabled'): _('Yes') if options.scheduler_enabled else _('No'),
        _('Master station configured'): _('Yes') if stations.master is not None else _('No'),
        _('Relay control enabled'): _('Yes') if plugin_options['relay'] else _('No'),
        _('Relay active'): _('Yes') if state['relay_active'] else _('No'),
        _('Selected stations'): len(selected_station_ids()),
        _('Last successful cycle'): (
            datetime_string(time.localtime(state['last_cycle']))
            if state['last_cycle'] else _('Not available')
        ),
        _('Last activation'): (
            datetime_string(time.localtime(state['last_activation']))
            if state['last_activation'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not worker_running:
        return {
            'status': 'error',
            'summary': _('Pressurizer worker is not running.'),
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
            'summary': _('Pressurizer is disabled.'),
            'details': details,
        }
    if stations.master is None:
        return {
            'status': 'warning',
            'summary': _('Pressurizer requires a configured master station.'),
            'details': details,
        }
    if not state['last_cycle']:
        return {
            'status': 'unknown',
            'summary': _('Pressurizer is waiting for its first scheduler check.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Pressurizer is responding.'),
        'details': details,
    }


################################################################################
# Web pages:                                                                   #
################################################################################
class settings_page(ProtectedPage):
    """Load an html page for entering voice notification adjustments"""

    def GET(self):
        try:
            return self.plugin_render.pressurizer(plugin_options, log.events(NAME))
        except:
            log.error(NAME, _('Pressurizer plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('Pressurizer -> settings_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            qdict = web.input(**plugin_options)
            verify_csrf(qdict)
            plugin_options.web_update(qdict) #for save multiple select

            if checker is not None:
                checker.update()

            if plugin_options['enabled']:
                log.clear(NAME) 
                log.info(NAME, _('Pressurizer is enabled.'))
            else:
                log.clear(NAME)
                log.info(NAME, _('Pressurizer is disabled.'))

            log.info(NAME, _('Options has updated.'))
            raise web.seeother(plugin_url(settings_page), True)
        except:
            log.error(NAME, _('Pressurizer plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('Pressurizer -> settings_page POST')
            return self.core_render.notice('/', msg)


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.pressurizer_help()
        except:
            log.error(NAME, _('Pressurizer plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('Pressurizer -> help_page GET')
            return self.core_render.notice('/', msg)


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
    state = state_copy(health_state, ('last_cycle', 'last_activation', 'relay_active', 'last_error'), health_lock)
    return snapshot('pressurizer', enabled=plugin_options.get('enabled', False), running=alive(checker), state=state,
                    data={'relay_active': state.get('relay_active')}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Cached pressurizer relay state and last check/activation/error timestamps.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
