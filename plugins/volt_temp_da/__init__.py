# -*- coding: utf-8 -*-
__author__ = u'Martin Pihrt'
# This plugin read data (temp or voltage) from I2C PCF8591 on adress 0x48. For temperature probe use LM35D (LM35DZ). 

import json
import time
import traceback
import os
from threading import Thread, Lock

import web

from ospy.log import log
from plugins import PluginOptions, plugin_url, plugin_data_dir, get_runtime
from ospy.webpages import ProtectedPage
from ospy.helpers import get_rpi_revision
from ospy.helpers import datetime_string, verify_csrf
from ospy.i2c_guard import i2c_transaction


NAME = 'Voltage and Temperature Monitor'
MENU =  _(u'Package: Voltage and Temperature Monitor')
LINK = 'settings_page'
ERROR_LOG_THROTTLE = 300
I2C_TIMEOUT = 2.0
I2C_PRIORITY = 'low'

pcf_options = PluginOptions(
    NAME,
    {'enabled': False,
     'enable_log': False,
     'log_interval': 1,
     'log_records': 0,
     'voltage': 5.0,

     'ad0_temp': False,
     'ad1_temp': False,
     'ad2_temp': False,
     'ad3_temp': False,

     'ad0_label': 'AD 1',
     'ad1_label': 'AD 2',
     'ad2_label': 'AD 3',
     'ad3_label': 'AD 4',

     'da_value': 0
    }
)
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_reading': 0,
    'last_error': 0,
    'last_error_message': '',
}


################################################################################
# Main function loop:                                                          #
################################################################################


class PCFSender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

        self.adc = None
        self.status = {}
        for i in range(4):
            self.status['ad%d_raw' % i] = 0
            self.status['ad%d' % i] = 0

        self._sleep_time = 0
        self._last_error_log = 0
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

    def _log_problem(self, message):
        now = time.time()
        with health_lock:
            health_state['last_error'] = now
            health_state['last_error_message'] = str(message).splitlines()[-1]
        if now - self._last_error_log >= ERROR_LOG_THROTTLE:
            log.error(NAME, message)
            self._last_error_log = now

    def _open_adc(self):
        try:
            import smbus  # for PCF 8591
            self.adc = smbus.SMBus(1 if get_rpi_revision() >= 2 else 0)
        except ImportError:
            log.warning(NAME, _(u'Could not import smbus.'))
            self.adc = None
        except Exception:
            self.adc = None
            self._log_problem(_(u'Voltage and Temperature Monitor plug-in') + ':\n' + traceback.format_exc())

    def close_adc(self):
        adc = self.adc
        self.adc = None
        if adc is not None:
            try:
                adc.close()
            except (AttributeError, OSError):
                pass

    def run(self):
        self._open_adc()

        try:
            while not self._stop_event.is_set():
                try:
                    normalize_options()
                    if self.adc is None:
                        self._open_adc()

                    if self.adc is not None and pcf_options['enabled']:  # if pcf plugin is enabled
                        log.clear(NAME)
                        for i in range(4):
                            val = read_AD(self.adc, i + 1)
                            self.status['ad%d_raw' % i] = val
                            self.status['ad%d' % i] = get_temp(val) if pcf_options['ad%d_temp' % i] else get_volt(val)

                        with health_lock:
                            health_state['last_reading'] = time.time()
                        log.info(NAME, datetime_string())
                        for i in range(4):
                            log.info(NAME, pcf_options['ad%d_label' % i] + ': ' + format(self.status['ad%d' % i],
                                                                                         pcf_options['ad%d_temp' % i]))

                        if pcf_options['enable_log']:
                            update_log(self.status)

                    write_DA(self.adc, pcf_options['da_value'])
                    self._sleep(max(60, pcf_options['log_interval'] * 60))

                except Exception:
                    self.close_adc()
                    self._log_problem(_(u'Voltage and Temperature Monitor plug-in') + ':\n' + traceback.format_exc())
                    self._sleep(60)
        finally:
            self.close_adc()


pcf_sender = None

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global pcf_sender
    if pcf_sender is None:
        pcf_sender = PCFSender()
       

def stop():
    global pcf_sender
    if pcf_sender is not None:
        pcf_sender.stop()
        runtime.request_stop()
        pcf_sender.close_adc()
        pcf_sender.join(15)
        if not pcf_sender.is_alive():
            pcf_sender = None


def get_volt(data):
    """Return voltage 0-XX V from number"""
    volt = data / 255.0 * pcf_options['voltage']
    volt = round(volt, 1)
    return volt


def safe_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def safe_float(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def normalize_options():
    pcf_options['log_interval'] = max(1, min(1440, safe_int(pcf_options.get('log_interval', 1), 1)))
    pcf_options['log_records'] = max(0, min(10000, safe_int(pcf_options.get('log_records', 0), 0)))
    pcf_options['voltage'] = max(0.1, min(15.0, safe_float(pcf_options.get('voltage', 5.0), 5.0)))
    pcf_options['da_value'] = max(0, min(255, safe_int(pcf_options.get('da_value', 0), 0)))


def get_temp(data):
    """Return temperature 0-100C from data"""
    """ 255 is 2^8, value where the analog value can be represented by PCD A/D converter. The actual voltage obtained by VOLTAGE_ON_AD_INPUT/ 255."""
    """ 1000 is used to change the unit from V to mV. """
    """ 10 is constant. Each 10 mV is directly proportional to 1 Celcius. """
    """ math: (supply voltage * 1000 / 255) / 10 """
    temp = data * (((pcf_options['voltage'])*1000.0/255.0) / 10.0) + 10
    temp = round(temp, 1)
    return temp


def format(ad_value, is_temp):
    if is_temp:
        return u'%.1f \u2103' % ad_value
    else:
        return '%.1f V' % ad_value


def read_AD(adc, pin):
    """Return number 0-255 from A/D PCF8591 to webpage."""
    result = 0
    if adc is not None:
        with i2c_transaction(timeout=I2C_TIMEOUT, priority=I2C_PRIORITY):
            adc.write_byte_data(0x48, (0x40 + pin), pin)
            result = adc.read_byte(0x48)
    return result


def write_DA(adc, value):  # PCF8591 D/A converter Y=(0-255) for future use
    """Write analog voltage to output"""
    if adc is not None:
        with i2c_transaction(timeout=I2C_TIMEOUT, priority=I2C_PRIORITY):
            adc.write_byte_data(0x48, 0x40, value)


def read_log():
    """Read pcf log from json file."""
    try:
        with open(os.path.join(plugin_data_dir(), 'log.json')) as logf:
            return json.load(logf)
    except (IOError, ValueError):
        return []


def write_log(json_data):
    """Write json to log file."""
    with open(os.path.join(plugin_data_dir(), 'log.json'), 'w') as outfile:
        json.dump(json_data, outfile)


def update_log(status):
    log_data = read_log()
    data = {'datetime': datetime_string()}
    for i in range(4):
        data['ad%d' % i] = format(status['ad%d' % i], pcf_options['ad%d_temp' % i])
    log_data.insert(0, data)
    if pcf_options['log_records'] > 0:
        log_data = log_data[:pcf_options['log_records']]
    write_log(log_data)


################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for entering pcf adjustments."""

    def GET(self):
        normalize_options()
        status = pcf_sender.status if pcf_sender is not None else {'ad0_raw': 0, 'ad1_raw': 0, 'ad2_raw': 0, 'ad3_raw': 0, 'ad0': 0, 'ad1': 0, 'ad2': 0, 'ad3': 0}
        return self.plugin_render.volt_temp_da(pcf_options, status, log.events(NAME))

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        pcf_options.web_update(qdict)
        normalize_options()

        if pcf_sender is not None:
            pcf_sender.update()                
        raise web.seeother(plugin_url(settings_page), True)


class help_page(ProtectedPage):
    """Load an html page for help page."""

    def GET(self):
        return self.plugin_render.volt_temp_da_help()        


class settings_json(ProtectedPage):
    """Returns plugin settings in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(pcf_options)


class log_json(ProtectedPage):
    """Returns plugin settings in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(read_log())


class log_csv(ProtectedPage):  # save log file from web as csv file type
    """Simple PCF Log API"""

    def GET(self):
        log_records = read_log()
        data = "Date/Time"
        for i in range(4):
            data += ";\t" + pcf_options['ad%d_label' % i]
        data += '\n'

        for record in log_records:
            data += record['datetime']
            for i in range(4):
                data += ";\t" + record['ad%d' % i]
            data += '\n'

        web.header('Content-Type', 'text/csv')
        return data


class delete_log_page(ProtectedPage):  # delete log file from web
    """Delete all pcflog log_records"""

    def GET(self):
        verify_csrf()
        write_log([])
        log.info(NAME, _('Deleted log file'))
        raise web.seeother(plugin_url(settings_page), True)


def health():
    """Return a compact status for the OSPy diagnostics page."""
    worker_alive = pcf_sender is not None and pcf_sender.is_alive()
    adc_open = pcf_sender is not None and pcf_sender.adc is not None
    with health_lock:
        state = dict(health_state)

    details = {
        'worker': _('Running') if worker_alive else _('Stopped'),
        'enabled': bool(pcf_options.get('enabled', False)),
        'i2c_address': '0x48',
        'i2c_device': _('Open') if adc_open else _('Unavailable'),
        'last_reading': state['last_reading'],
        'last_error': state['last_error'],
    }
    if pcf_sender is not None:
        details['channels'] = [pcf_sender.status['ad%d' % i] for i in range(4)]
    if state['last_error_message']:
        details['error'] = state['last_error_message']

    if not worker_alive:
        status = 'error'
        summary = _('Voltage and temperature worker is not running.')
    elif not pcf_options.get('enabled', False):
        status = 'unknown'
        summary = _('Voltage and temperature monitoring is disabled.')
    elif not adc_open:
        status = 'error'
        summary = _('PCF8591 is not available.')
    elif state['last_error'] and state['last_error'] > state['last_reading']:
        status = 'warning'
        summary = _('Voltage and temperature monitoring reported an error.')
    else:
        status = 'ok'
        summary = _('PCF8591 is responding.')
    return {'status': status, 'summary': summary, 'details': details}

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(health_state, ('last_reading', 'last_error'), health_lock)
    return snapshot('volt_temp_da', enabled=pcf_options.get('enabled', False), running=alive(pcf_sender), state=state,
                    data={'channels': [dict(id=i, name=pcf_options.get('ad%d_label' % i), value=worker_values(pcf_sender, ('ad%d' % i,)).get('ad%d' % i), raw=worker_values(pcf_sender, ('ad%d_raw' % i,)).get('ad%d_raw' % i), unit='C' if pcf_options.get('ad%d_temp' % i) else 'V') for i in range(4)], 'dac_value': pcf_options.get('da_value')}, measured=True, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='All four ADC voltages/LM35 temperatures and raw values, plus configured DAC output.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
