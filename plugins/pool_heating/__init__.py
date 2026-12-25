# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'

import json
import time
import datetime
import traceback
import os
from threading import Thread, Lock

import web
import plugins as plugin_manager

from ospy.options import options
from ospy.log import log
from plugins import PluginOptions, plugin_url, plugin_data_dir, get_runtime
from ospy.webpages import ProtectedPage
from ospy.helpers import get_rpi_revision
from ospy.helpers import datetime_string, verify_csrf
from ospy import helpers
from ospy.stations import stations
from ospy.sensors import sensors

from ospy.webpages import showInFooter # Enable plugin to display readings in UI footer
#from ospy.webpages import showOnTimeline # Enable plugin to display station data on timeline


NAME = 'Pool Heating'
MENU =  _('Package: Pool Heating')
LINK = 'settings_page'
MAIN_LOOP_SLEEP = 2
SENSOR_REFRESH_INTERVAL = 30
STATUS_LOG_INTERVAL = 30
ERROR_LOG_THROTTLE = 300


plugin_options = PluginOptions(
    NAME,
    {
    'enabled_a': False,   # enable or disable regulation A
    'probe_A_on': 0,      # for selector temperature probe A ON (0-5)
    'probe_A_off': 0,     # for selector temperature probe A OFF (0-5)
    'temp_a_on': 6,       # temperature for output A ON
    'temp_a_off': 3,      # temperature for output A OFF
    'control_output_A': 0,# selector for output A (0 to station count)
    'reg_mm': 60,         # min for maximal runtime
    'reg_ss': 0,          # sec for maximal runtime
    'probe_A_on_sens': 0, # for selector from sensors xx - temperature ON
    'probe_A_off_sens': 0,# for selector from sensors xx - temperature OFF
    'sensor_probe': 0,    # selector for type probes: 0=none, 1=sensors, 2=air temp plugin
    'use_footer': True,   # show data from plugin in footer on home page
    'sendeml': True,      # send e-mail with error
    'emlsubject': _('Report from OSPy Pool Heating plugin'),
    'temp_safety': 5,     # temperature diference for test
    'safety_mm': 5,       # simply put, if the temperature is higher and it takes xxmin then it means that the pump is not running or that it is idling (no water). A fault e-mail is sent and the station is switched off permanently.
    'enabled_safety': False,   # enable or disable safety
    'eplug': 0,           # email plugin type (email notifications or email notifications SSL)
    }
)


global status
_last_error_log = {}
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_cycle': 0,
    'pool_temperature': None,
    'solar_temperature': None,
    'regulation_enabled': False,
    'safety_shutdown': False,
    'state': '',
    'last_error': 0,
    'last_error_message': '',
}

def plugin_is_running(module):
    try:
        return module in plugin_manager.running()
    except Exception:
        return False


def log_pool_problem(key, message):
    now = time.time()
    last = _last_error_log.get(key, 0)
    if now - last >= ERROR_LOG_THROTTLE:
        _last_error_log[key] = now
        log.error(NAME, message)


def selected_station():
    try:
        index = int(plugin_options['control_output_A'])
        if index < 0 or index >= stations.count():
            return None
        return stations.get(index)
    except Exception:
        return None


def stop_pool_run(station):
    sid = station.index
    stopped = False
    active = log.active_runs()
    for interval in active:
        if interval['station'] == sid and interval.get('program_name') == _('Pool Heating'):
            stations.deactivate(sid)
            log.finish_run(interval)
            stopped = True
    return stopped

################################################################################
# Main function loop:                                                          #
################################################################################


class Sender(Thread):

    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

        self.status = {}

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

    def _try_read(self, val):
        try:
            return val
        except:
            pass
            return -127.0

    def run(self):
        temperature_ds = [-127,-127,-127,-127,-127,-127]
        msg_a_on = True
        msg_a_off = True
        last_text = ''
        last_sensor_refresh = 0

        send = False
 
        temp_sw = None

        if plugin_options['use_footer']:
            temp_sw = showInFooter() #  instantiate class to enable data in footer
            temp_sw.button = "pool_heating/settings"   # button redirect on footer
            temp_sw.label =  _('Pool Heating')        # label on footer

        ds_a_on  = -127.0
        ds_a_off = -127.0

        millis = 0                                 # timer for clearing status on the web pages after 5 sec
        last_millis = int(round(time.time() * 1000))

        safety_start = datetime.datetime.now()
        safety_end = datetime.datetime.now() + datetime.timedelta(minutes=plugin_options['safety_mm'])

        a_state = -3                               # for state in footer "Waiting."
        regulation_text = _('Waiting to turned on or off.')

        if not plugin_options['enabled_a']:
            a_state = -1                           # for state in footer "Waiting (not enabled regulation in options)."

        log.info(NAME, datetime_string() + ' ' + _('Waiting.'))
        end = datetime.datetime.now()

        while not self._stop_event.is_set():
            try:
                if plugin_options["sensor_probe"] == 2 and time.time() - last_sensor_refresh >= SENSOR_REFRESH_INTERVAL: # loading probe name from plugin air_temp_humi
                    try:
                        last_sensor_refresh = time.time()
                        if not plugin_is_running('air_temp_humi'):
                            raise Exception(_('The plug-in is not running.'))
                        from plugins.air_temp_humi import plugin_options as air_temp_data
                        self.status['ds_name_0'] = air_temp_data['label_ds0']
                        self.status['ds_name_1'] = air_temp_data['label_ds1']
                        self.status['ds_name_2'] = air_temp_data['label_ds2']
                        self.status['ds_name_3'] = air_temp_data['label_ds3']
                        self.status['ds_name_4'] = air_temp_data['label_ds4']
                        self.status['ds_name_5'] = air_temp_data['label_ds5']
                        self.status['ds_count']  = air_temp_data['ds_used']

                        from plugins.air_temp_humi import DS18B20_read_probe                    # value with temperature from probe DS1-DS6
                        temperature_ds = [DS18B20_read_probe(0), DS18B20_read_probe(1), DS18B20_read_probe(2), DS18B20_read_probe(3), DS18B20_read_probe(4), DS18B20_read_probe(5)]

                    except:
                        log_pool_problem('air_temp_humi', _('Unable to load settings from Air Temperature and Humidity Monitor plugin! Is the plugin Air Temperature and Humidity Monitor installed and set up?'))
                        self.status['ds_count'] = 0
                        pass

                # regulation
                if plugin_options['enabled_a'] and plugin_options["sensor_probe"] != 0:# enabled regulation and selected input for probes sensor/airtemp plugin
                    if plugin_options["sensor_probe"] == 1 and sensors.count()>0:
                        sensor_on = sensors.get(int(plugin_options['probe_A_on_sens']))#  pool
                        if sensor_on.sens_type == 5:                                   # temperature sensor
                            ds_a_on = self._try_read(sensor_on.last_read_value)
                        elif sensor_on.sens_type == 6 and sensor_on.multi_type == 0:   # multitemperature sensor DS1
                            ds_a_on = self._try_read(sensor_on.last_read_value[0])
                        elif sensor_on.sens_type == 6 and sensor_on.multi_type == 1:   # multitemperature sensor DS2
                            ds_a_on = self._try_read(sensor_on.last_read_value[1])
                        elif sensor_on.sens_type == 6 and sensor_on.multi_type == 2:   # multitemperature sensor DS3
                            ds_a_on = self._try_read(sensor_on.last_read_value[2])
                        elif sensor_on.sens_type == 6 and sensor_on.multi_type == 3:   # multitemperature sensor DS4
                            ds_a_on = self._try_read(sensor_on.last_read_value[3])
                        else:
                            ds_a_on = -127.0

                        sensor_off = sensors.get(int(plugin_options['probe_A_off_sens']))#  solar
                        if sensor_off.sens_type == 5:                                    # temperature sensor
                            ds_a_off = self._try_read(sensor_off.last_read_value)
                        elif sensor_off.sens_type == 6 and sensor_off.multi_type == 0:   # multitemperature sensor DS1
                            ds_a_off = self._try_read(sensor_off.last_read_value[0])
                        elif sensor_off.sens_type == 6 and sensor_off.multi_type == 1:   # multitemperature sensor DS2
                            ds_a_off = self._try_read(sensor_off.last_read_value[1])
                        elif sensor_off.sens_type == 6 and sensor_off.multi_type == 2:   # multitemperature sensor DS3
                            ds_a_off = self._try_read(sensor_off.last_read_value[2])
                        elif sensor_off.sens_type == 6 and sensor_off.multi_type == 3:   # multitemperature sensor DS4
                            ds_a_off = self._try_read(sensor_off.last_read_value[3])
                        else:
                            ds_a_off = -127.0

                    elif plugin_options["sensor_probe"] == 2:
                        ds_a_on = temperature_ds[plugin_options['probe_A_on']]           #  pool  
                        ds_a_off = temperature_ds[plugin_options['probe_A_off']]         #  solar
                        
                    station_a = selected_station()
                    if station_a is None:
                        raise Exception(_('Selected output is not available.'))

                    # only for testing... without airtemp plugin or sensors
                    #ds_a_on = 15
                    #ds_a_off = 25

                    probes_ok = True
                    if ds_a_on == -127.0 or ds_a_off == -127.0:
                        probes_ok = False
                        a_state = -2
                        # The station switches off if the sensors has a fault
                        if stop_pool_run(station_a):
                            regulation_text = datetime_string() + ' ' + _('Regulation set OFF.') + ' ' + ' (' + _('Output') + ' ' +  str(station_a.index+1) + ').'
                            log.clear(NAME)
                            log.info(NAME, regulation_text)
                        # release msg_a_on and msg_a_off to true for future regulation (after probes is ok)
                        msg_a_on = True
                        msg_a_off = True

                    if (ds_a_off - ds_a_on) > plugin_options['temp_a_on'] and probes_ok: # ON
                        a_state = 1
                        if msg_a_on:
                            msg_a_on = False
                            msg_a_off = True
                            regulation_text = datetime_string() + ' ' + _('Regulation set ON.') + ' ' + ' (' + _('Output') + ' ' +  str(station_a.index+1) + ').'
                            log.clear(NAME) 
                            log.info(NAME, regulation_text)
                            start = datetime.datetime.now()
                            sid = station_a.index
                            end = datetime.datetime.now() + datetime.timedelta(seconds=plugin_options['reg_ss'], minutes=plugin_options['reg_mm'])
                            new_schedule = {
                                'active': True,
                                'program': -1,
                                'station': sid,
                                'program_name': _('Pool Heating'),
                                'fixed': True,
                                'cut_off': 0,
                                'manual': True,
                                'blocked': False,
                                'start': start,
                                'original_start': start,
                                'end': end,
                                'uid': '%s-%s-%d' % (str(start), "Manual", sid),
                                'usage': stations.get(sid).usage
                            }

                            log.start_run(new_schedule)
                            stations.activate(new_schedule['station'])

                            if plugin_options['enabled_safety']:                              # safety check
                                safety_end = datetime.datetime.now() + datetime.timedelta(minutes=plugin_options['safety_mm'])

                    if (ds_a_off - ds_a_on) < plugin_options['temp_a_off'] and probes_ok: # OFF
                        a_state = 0
                        if msg_a_off:
                            msg_a_off = False
                            msg_a_on = True
                            regulation_text = datetime_string() + ' ' + _('Regulation set OFF.') + ' ' + ' (' + _('Output') + ' ' +  str(station_a.index+1) + ').'
                            log.clear(NAME)
                            log.info(NAME, regulation_text)
                            stop_pool_run(station_a)

                            if plugin_options['enabled_safety']:                              # safety check
                                safety_end = datetime.datetime.now() + datetime.timedelta(minutes=plugin_options['safety_mm'])

                    ### if "pool" end in schedule release msg_a_on to true in regulation for next scheduling ###
                    now = datetime.datetime.now()
                    if now > end:
                        msg_a_off = False
                        msg_a_on = True
                        if probes_ok:
                            a_state = -3

                    if plugin_options['enabled_safety']:                                      # safety check
                        safety_start = datetime.datetime.now()
                        if safety_start > safety_end and probes_ok:                           # is time for check
                            if (ds_a_off - ds_a_on) > plugin_options['temp_safety']:          # temperature difference is bigger
                                a_state = -4
                                msg_a_off = False
                                msg_a_on = True
                                regulation_text = datetime_string() + ' ' + _('Safety shutdown!') + ' ' + ' (' + _('Output') + ' ' +  str(station_a.index+1) + ').\n' + _('Regulation disabled!')
                                log.clear(NAME)
                                log.info(NAME, regulation_text)
                                stop_pool_run(station_a)
                                send = plugin_options['sendeml']        # send e-mail
                                plugin_options['enabled_a'] = False     # disabling plugin

                else:
                    if a_state != -4:                                   # if safety error not print waiting also safety shutdown!
                        a_state = -1

                # footer text
                tempText = ' '

                if a_state == 0:
                    tempText += regulation_text
                if a_state == 1:
                    tempText += regulation_text
                if a_state == -1:
                    tempText = _('Waiting (not enabled regulation in options, or not selected input).')
                if a_state == -2:
                    tempText = _('Some probe shows a fault, regulation is blocked!')
                if a_state == -3:
                    tempText = _('Waiting.')
                if a_state == -4:
                    tempText = _('Safety shutdown!')

                if plugin_options['use_footer']:
                    if temp_sw is not None:
                        temp_sw.val = tempText.encode('utf8').decode('utf8')    # value on footer

                with health_lock:
                    health_state['last_cycle'] = time.time()
                    health_state['pool_temperature'] = None if ds_a_on == -127.0 else ds_a_on
                    health_state['solar_temperature'] = None if ds_a_off == -127.0 else ds_a_off
                    health_state['regulation_enabled'] = bool(plugin_options['enabled_a'])
                    health_state['safety_shutdown'] = a_state == -4
                    health_state['state'] = tempText.strip()
                    health_state['last_error_message'] = ''

                self._sleep(MAIN_LOOP_SLEEP)

                millis = int(round(time.time() * 1000))
                if (millis - last_millis) > STATUS_LOG_INTERVAL * 1000:
                    last_millis = millis
                    log.clear(NAME)
                    if plugin_options["sensor_probe"] == 1:
                        try:
                            if options.temp_unit == 'C':
                                log.info(NAME, datetime_string() + '\n' + sensor_on.name + ' (' + _('Pool') + ') %.1f \u2103 \n' % ds_a_on + sensor_off.name + ' ('+ _('Solar') + ') %.1f \u2103' % ds_a_off)
                            else:
                                log.info(NAME, datetime_string() + '\n' + sensor_on.name + ' (' + _('Pool') + ') %.1f \u2109 \n' % ds_a_on + sensor_off.name + ' ('+ _('Solar') + ') %.1f \u2103' % ds_a_off)
                        except:
                            pass
                    elif plugin_options["sensor_probe"] == 2:
                        log.info(NAME, datetime_string() + '\n' + _('Pool') + ' %.1f \u2103 \n' % ds_a_on + _('Solar') + ' %.1f \u2103' % ds_a_off)
                        
                    if last_text != tempText:
                        log.info(NAME, tempText)
                        last_text = tempText

                if send:
                    msg = '<b>' + _('Pool Heating plug-in') + '</b> ' + '<br><p style="color:red;">' + _('System detected error: The temperature did not drop when the pump was switched on after the setuped time. Stations set to OFF. Safety shutdown!') + '</p>'
                    msglog= _('System detected error: The temperature did not drop when the pump was switched on after the setuped time. Stations set to OFF. Safety shutdown!')
                    send = False
                    try:
                        try_mail = None
                        if plugin_options['eplug']==0: # email_notifications
                            from plugins.email_notifications import try_mail
                        if plugin_options['eplug']==1: # email_notifications SSL
                            from plugins.email_notifications_ssl import try_mail
                        if try_mail is not None:
                            try_mail(msg, msglog, attachment=None, subject=plugin_options['emlsubject']) # try_mail(text, logtext, attachment=None, subject=None)

                    except Exception:
                        log_pool_problem('send_email', _('Pool Heating plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
                        self._sleep(MAIN_LOOP_SLEEP)
 
            except Exception:
                message = traceback.format_exc().splitlines()[-1]
                with health_lock:
                    health_state['last_error'] = time.time()
                    health_state['last_error_message'] = message
                log_pool_problem('run_loop', _('Pool Heating plug-in') + ': ' + message)
                self._sleep(60)
          
sender = None

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global sender
    if sender is None:
        sender = Sender()
       

def stop():
    global sender
    if sender is not None:
       sender.stop()
       sender.join(15)
       if sender.is_alive():
           log.error(NAME, _('The plug-in worker did not stop within the timeout.'))
       else:
           sender = None
       station = selected_station()
       if station is not None:
           stop_pool_run(station)


def health():
    """Return regulation, temperature, safety and worker state."""
    with health_lock:
        state = dict(health_state)
    worker_running = sender is not None and sender.is_alive()
    station = selected_station()
    details = {
        _('Worker thread'): _('Running') if worker_running else _('Stopped'),
        _('Regulation enabled'): _('Yes') if state['regulation_enabled'] else _('No'),
        _('Safety shutdown'): _('Yes') if state['safety_shutdown'] else _('No'),
        _('Selected output'): (
            str(station.index + 1) if station is not None else _('Not available')
        ),
        _('Pool temperature'): (
            '{:.1f}'.format(state['pool_temperature'])
            if state['pool_temperature'] is not None else _('Not available')
        ),
        _('Solar temperature'): (
            '{:.1f}'.format(state['solar_temperature'])
            if state['solar_temperature'] is not None else _('Not available')
        ),
        _('Regulation state'): state['state'] or _('Not available'),
        _('Last successful cycle'): (
            datetime_string(time.localtime(state['last_cycle']))
            if state['last_cycle'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not worker_running:
        return {
            'status': 'error',
            'summary': _('Pool Heating worker is not running.'),
            'details': details,
        }
    if state['safety_shutdown']:
        return {
            'status': 'error',
            'summary': _('Pool Heating is in safety shutdown.'),
            'details': details,
        }
    if state['last_error'] and state['last_error'] >= state['last_cycle']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if not state['last_cycle']:
        return {
            'status': 'unknown',
            'summary': _('Pool Heating is waiting for its first control cycle.'),
            'details': details,
        }
    if state['regulation_enabled'] and (
            state['pool_temperature'] is None or state['solar_temperature'] is None):
        return {
            'status': 'warning',
            'summary': _('One or more configured pool temperatures are not available.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Pool Heating is responding.'),
        'details': details,
    }


################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for entering adjustments and deleting logs"""

    def GET(self):
        try:
            global sender
            if sender is not None:
                sender.update()
            status = sender.status if sender is not None else {}
            return self.plugin_render.pool_heating(plugin_options, log.events(NAME), status)
        except:
            log.error(NAME, _('Pool Heating plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('pool_heating -> settings_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            global sender
            qdict = web.input()
            verify_csrf(qdict)
            plugin_options.web_update(qdict)

            if sender is not None:
                sender.update()
                log.clear(NAME)
            raise web.seeother(plugin_url(settings_page), True)
        except:
            log.error(NAME, _('Pool Heating plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('pool_heating -> settings_page POST')
            return self.core_render.notice('/', msg) 


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.pool_heating_help()
        except:
            log.error(NAME, _('Pool Heating plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('pool_heating -> help_page GET')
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
    state = state_copy(health_state, ('last_cycle', 'pool_temperature', 'solar_temperature', 'regulation_enabled', 'safety_shutdown', 'state', 'last_error'), health_lock)
    return snapshot('pool_heating', enabled=plugin_options.get('enabled_a'), running=alive(sender), state=state,
                    data=select(state, ('pool_temperature', 'solar_temperature', 'regulation_enabled', 'safety_shutdown', 'state')), measured=True, max_age=300,
                    units={'pool_temperature': 'C', 'solar_temperature': 'C'})


def mcp_register(register):
    register(name='status', description='Pool and solar temperatures in Celsius, regulation state and safety-shutdown flag.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
