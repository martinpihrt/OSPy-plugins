# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'
# this plugins check power line and shutdown ospi system (count down to reconect power line) and shutdown UPS after time.

import json
import time
import datetime
import sys
import os
import traceback
import mimetypes

from threading import Thread, Lock

import web
from ospy.helpers import poweroff
from ospy.log import log, logEM
from plugins import PluginOptions, plugin_url, plugin_data_dir, get_runtime
from ospy.webpages import ProtectedPage
from ospy.helpers import datetime_string, verify_csrf
from ospy.options import options
from ospy import helpers

from ospy.webpages import showInFooter # Enable plugin to display readings in UI footer


NAME = 'UPS Monitor'
MENU =  _('Package: UPS Monitor')
LINK = 'settings_page'
MAIN_LOOP_SLEEP = 2
COUNTDOWN_LOG_STEP = 60
COUNTDOWN_FINAL_LOG_STEP = 10

ups_options = PluginOptions(
    NAME,
    {
        'time': 60, # in minutes
        'ups': False,
        'shutdown_enabled': True,                     # preserve legacy shutdown behaviour by default
        'sendeml': False,
        'emlsubject': _('Report from OSPy UPS plugin'),
        'enable_log': False,
        'log_records': 0,                             # 0 = unlimited
        'use_footer': True,                           # show data from plugin in footer on home page
        'eplug': 0,                                   # email plugin type (email notifications or email notifications SSL)
        'en_sql_log': False,                          # logging temperature to sql database
        'type_log': 0,                                # 0 = show log and graph from local log file, 1 = from database
        'dt_from' : '2024-01-01T00:00',               # for graph history (from date time ex: 2024-02-01T6:00)
        'dt_to' : '2024-01-01T00:00',                 # for graph history (to date time ex: 2024-03-17T12:00)
    }
)
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_check': 0,
    'power_fault': None,
    'last_error': 0,
    'last_error_message': '',
}

################################################################################
# GPIO input pullup and output:                                                #
################################################################################

import RPi.GPIO as GPIO  # RPi hardware

pin_power_ok = 16 # GPIO23
pin_ups_down = 18 # GPIO24

try:
    GPIO.setup(pin_power_ok, GPIO.IN, pull_up_down=GPIO.PUD_UP)
except NameError:
    pass

try:
    GPIO.setmode(GPIO.BOARD) ## Use board pin numbering
    GPIO.setup(pin_ups_down, GPIO.OUT)
    GPIO.output(pin_ups_down, GPIO.LOW)
except NameError:
    pass


################################################################################
# Main function loop:                                                          #
################################################################################


def automatic_shutdown_enabled(settings=None):
    """Return whether a confirmed power fault may shut down OSPy and the UPS."""
    settings = ups_options if settings is None else settings
    return bool(settings.get('shutdown_enabled', True))


def countdown_label():
    """Return a label that accurately describes the configured fault action."""
    if automatic_shutdown_enabled():
        return _('Time to shutdown')
    return _('Power-fault confirmation countdown')

class UPSSender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

        self.status = {}
        self.status['power%d'] = 0
        self.status['countdown_remaining'] = None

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

    def _perform_shutdown(self):
        """Pulse the UPS shutdown output and request an OSPy system shutdown."""
        GPIO.output(pin_ups_down, GPIO.HIGH)
        self._sleep(4)
        GPIO.output(pin_ups_down, GPIO.LOW)
        poweroff(1, True)

    def run(self):
        reboot_time = False
        once = True
        once_two = True
        once_three = False
        monitor_only_alerted = False
        last_countdown_log = None

        last_time = int(time.time())

        ups_mon = None

        if ups_options['use_footer']:
            ups_mon = showInFooter() #  instantiate class to enable data in footer
            ups_mon.button = "ups_adj/settings"            # button redirect on footer
            ups_mon.label =  _('UPS')                      # label on footer

        while not self._stop_event.is_set():
            try:
                if ups_options['ups']:                                     # if ups plugin is enabled
                    test = get_check_power()
                    with health_lock:
                        health_state['last_check'] = time.time()
                        health_state['power_fault'] = bool(test)
                        health_state['last_error_message'] = ''
                
                    if not test:
                        text = _(u'OK')
                    else:
                        text = _(u'FAULT')
                    self.status['power%d'] = text

                    if ups_options['use_footer']:
                        if ups_mon is not None:
                            ups_mon.val = text.encode('utf8').decode('utf8')              # value on footer

                    if not test:
                        last_time = int(time.time())
                        reboot_time = False
                        monitor_only_alerted = False
                        self.status['countdown_remaining'] = None
                        last_countdown_log = None

                    if test:                                               # if power line is not active
                        if monitor_only_alerted and automatic_shutdown_enabled():
                            # Start a new full countdown when shutdown is enabled
                            # during an already confirmed monitor-only incident.
                            monitor_only_alerted = False
                            once_two = True
                            last_time = int(time.time())
                            last_countdown_log = None
                        if not monitor_only_alerted:
                            reboot_time = True                             # start countdown timer
                        if once:
                            # send email with info power line fault
                            msg = '<b>' + _('UPS plug-in') + '</b> ' + '<br><p style="color:red;">' + _('Detected fault on power line.') + '</p>'
                            msglog = _('UPS plug-in') + ': ' + _('Detected fault on power line.')
                            log.info(NAME, msglog)
                            if ups_options['sendeml']:                       # if enabled send email
                                try:
                                    try_mail = None
                                    if ups_options['eplug']==0: # email_notifications
                                        from plugins.email_notifications import try_mail
                                    if ups_options['eplug']==1: # email_notifications SSL
                                        from plugins.email_notifications_ssl import try_mail    
                                    if try_mail is not None:
                                        try_mail(msg, msglog, attachment=None, subject=ups_options['emlsubject']) # try_mail(text, logtext, attachment=None, subject=None)

                                except Exception:
                                    log.error(NAME, _('UPS plug-in') + ':\n' + traceback.format_exc())
                                once_three = True
                            if ups_options['enable_log'] or ups_options['en_sql_log']:
                                update_log(0)
                            once = False

                    if reboot_time and test:
                        count_val = int(ups_options['time']) * 60             # value for countdown
                        actual_time = int(time.time())
                        remaining = max(0, count_val - (actual_time - last_time))
                        self.status['countdown_remaining'] = remaining
                        countdown_log = countdown_log_marker(remaining)
                        if countdown_log != last_countdown_log:
                            last_countdown_log = countdown_log
                            log.clear(NAME)
                            log.info(NAME, countdown_label() + ': ' + format_seconds(remaining))
                        if ((actual_time - last_time) >= count_val):        # if countdown is 0
                            last_time = actual_time
                            test = get_check_power()
                            if test:                                         # if power line is current not active
                                log.clear(NAME)
                                shutdown_enabled = automatic_shutdown_enabled()
                                if shutdown_enabled:
                                    if ups_options['sendeml']:
                                        action_message = _('Power line was not restored in time. An E-mail will be sent and the system will shut down.')
                                    else:
                                        action_message = _('Power line was not restored in time. The system will shut down.')
                                else:
                                    if ups_options['sendeml']:
                                        action_message = _('Power line was not restored in time. An E-mail will be sent, but automatic system shutdown is disabled and monitoring continues.')
                                    else:
                                        action_message = _('Power line was not restored in time. Automatic system shutdown is disabled and monitoring continues.')
                                log.info(NAME, action_message)
                                reboot_time = False
                                if ups_options['sendeml']:                    # if enabled send email
                                    if once_two:
                                        msg = '<b>' + _('UPS plug-in') + '</b> ' + '<br><p style="color:red;">' + action_message + '</p>'
                                        msglog = _('UPS plug-in') + ': ' + action_message
                                        try:
                                            try_mail = None
                                            if ups_options['eplug']==0: # email_notifications
                                                from plugins.email_notifications import try_mail
                                            if ups_options['eplug']==1: # email_notifications SSL
                                                from plugins.email_notifications_ssl import try_mail    
                                            if try_mail is not None:                                            
                                                try_mail(msg, msglog, attachment=None, subject=ups_options['emlsubject']) # try_mail(text, logtext, attachment=None, subject=None)

                                        except Exception:
                                            log.error(NAME, _('UPS plug-in') + ':\n' + traceback.format_exc()) 
                                        once_two = False

                                if shutdown_enabled:
                                    self._perform_shutdown()
                                else:
                                    monitor_only_alerted = True
                                    self.status['countdown_remaining'] = 0

                    if not test:
                        if once_three:
                            if ups_options['sendeml']:                     # if enabled send email
                                msg = '<b>' + _('UPS plug-in') + '</b> ' + '<br><p style="color:green;">' + _('Power line has restored - OK.') + '</p>'
                                msglog = _('UPS plug-in') + ': ' +  _('Power line has restored - OK.')
                                log.clear(NAME)
                                log.info(NAME, msglog)
                                try:
                                    try_mail = None
                                    if ups_options['eplug']==0: # email_notifications
                                        from plugins.email_notifications import try_mail
                                    if ups_options['eplug']==1: # email_notifications SSL
                                        from plugins.email_notifications_ssl import try_mail    
                                    if try_mail is not None:
                                        try_mail(msg, msglog, attachment=None, subject=ups_options['emlsubject']) # try_mail(text, logtext, attachment=None, subject=None)

                                except Exception:     
                                    log.error(NAME, _('UPS plug-in') + ':\n' + traceback.format_exc()) 

                            once = True
                            once_two = True
                            once_three = False
                            monitor_only_alerted = False
                            reboot_time = False
                            self.status['countdown_remaining'] = None
                            last_countdown_log = None
                            if ups_options['enable_log'] or ups_options['en_sql_log']:
                                update_log(1)

                self._sleep(MAIN_LOOP_SLEEP)

            except Exception:
                message = traceback.format_exc().splitlines()[-1]
                with health_lock:
                    health_state['last_error'] = time.time()
                    health_state['last_error_message'] = message
                log.error(NAME, _('UPS plug-in') + ': \n' + traceback.format_exc())
                self._sleep(60)


ups_sender = None

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global ups_sender
    if ups_sender is None:
        ups_sender = UPSSender()
        log.clear(NAME)
        log.info(NAME, _('UPS plugin is started.'))


def stop():
    global ups_sender
    if ups_sender is not None:
        ups_sender.stop()
        ups_sender.join(15)
        if ups_sender.is_alive():
            log.error(NAME, _('The plug-in worker did not stop within the timeout.'))
        else:
            ups_sender = None
    try:
        GPIO.output(pin_ups_down, GPIO.LOW)
    except Exception:
        log.error(NAME, _('Unable to release the UPS shutdown output.'))


def health():
    """Return power input, shutdown countdown and worker state."""
    with health_lock:
        state = dict(health_state)
    worker_running = ups_sender is not None and ups_sender.is_alive()
    countdown = (
        ups_sender.status.get('countdown_remaining') if ups_sender is not None else None
    )
    details = {
        _('Worker thread'): _('Running') if worker_running else _('Stopped'),
        _('UPS monitoring enabled'): _('Yes') if ups_options['ups'] else _('No'),
        _('Automatic system shutdown'): _('Enabled') if automatic_shutdown_enabled() else _('Disabled'),
        _('Power line'): (
            _('Fault') if state['power_fault'] else _('OK')
            if state['power_fault'] is not None else _('Not available')
        ),
        _('Shutdown countdown'): (
            format_seconds(countdown) if countdown is not None else _('Not active')
        ),
        _('Shutdown delay'): '{} min'.format(ups_options['time']),
        _('Last power-line check'): (
            datetime_string(time.localtime(state['last_check']))
            if state['last_check'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not worker_running:
        return {
            'status': 'error',
            'summary': _('UPS Monitor worker is not running.'),
            'details': details,
        }
    if not ups_options['ups']:
        return {
            'status': 'unknown',
            'summary': _('UPS monitoring is disabled.'),
            'details': details,
        }
    if state['last_error'] and state['last_error'] >= state['last_check']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if state['power_fault']:
        return {
            'status': 'error',
            'summary': _('A power-line fault is active.'),
            'details': details,
        }
    if not state['last_check']:
        return {
            'status': 'unknown',
            'summary': _('UPS Monitor is waiting for its first power-line check.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('UPS Monitor is responding.'),
        'details': details,
    }


def mcp_status():
    """Return bounded, machine-readable cached UPS data without accessing GPIO."""
    with health_lock:
        state = dict(health_state)
    worker = ups_sender
    worker_running = worker is not None and worker.is_alive()
    monitoring = bool(ups_options['ups'])
    last_check = state['last_check'] or None
    elapsed = time.time() - last_check if last_check is not None else None
    age = int(elapsed) if elapsed is not None and elapsed >= 0 else None
    error = bool(state['last_error'] and state['last_error'] >= (last_check or 0))
    # Avoid reporting stale or unobserved values as a healthy power line.
    valid = (worker_running and monitoring and not error and age is not None
             and elapsed <= 30 and isinstance(state['power_fault'], bool))
    fault = state['power_fault'] if valid else None
    countdown = worker.status.get('countdown_remaining') if fault is True else None
    return {
        'worker_running': worker_running,
        'monitoring_enabled': monitoring,
        'automatic_shutdown_enabled': automatic_shutdown_enabled(),
        'power_fault': fault,
        'power_line': 'fault' if fault is True else 'ok' if fault is False else 'unknown',
        'shutdown_countdown_seconds': countdown,
        'shutdown_delay_minutes': int(ups_options['time']),
        'last_check_unix': last_check,
        'last_check_age_seconds': age,
        'measurement_valid': valid,
        'measurement_error': error,
    }


def mcp_register(register):
    """Expose only explicitly registered read-only information to MCP clients."""
    register(name='status',
             description='Read cached UPS mains state, monitoring and shutdown countdown; '
                         'unknown means no fresh valid measurement. Does not measure battery charge.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')


def mobile_status():
    result = health()
    return {
        'status': result.get('status', 'unknown'),
        'title': _('UPS Monitor'),
        'summary': result.get('summary', ''),
        'updated': (
            datetime_string(time.localtime(health_state['last_check']))
            if health_state['last_check'] else ''
        ),
    }


def mobile_cards(from_time=None, to_time=None, max_points=400):
    power = get_power_state_data()
    source = 'sql' if ups_options.get('type_log', 0) == 1 else 'local'
    try:
        graph_data = read_graph_sql_log() if source == 'sql' else read_graph_log()
    except Exception:
        graph_data = []
    from .mobile_history import build
    series, history = build(graph_data, from_time, to_time, max_points, source,
                            live_value=power.get('state'), label=_('Power line'))
    return [{
        'id': 'power',
        'title': _('Power line'),
        'metrics': [
            {'label': _('State'), 'value': power.get('ups_state', ''), 'unit': ''},
            {'label': _('Automatic system shutdown'),
             'value': _('Enabled') if automatic_shutdown_enabled() else _('Disabled'),
             'unit': ''},
            {'label': _('Shutdown countdown'),
             'value': (
                 format_seconds(power['countdown_remaining'])
                 if power.get('countdown_remaining') is not None
                 else _('Not active')
             ), 'unit': ''},
            {'label': _('Shutdown delay'), 'value': ups_options.get('time', 0),
             'unit': 'min'},
        ],
        'series': series,
        'history': history,
    }]


def get_check_power_str():
    if GPIO.input(pin_power_ok) == 0:
        pwr = _('GPIO Pin = 0 Power line is OK.')
    else:
        pwr = _('GPIO Pin = 1 Power line ERROR.')
    return pwr


def get_check_power():
    try:
        if GPIO.input(pin_power_ok):  # power line detected
            pwr = 1
        else:
            pwr = 0
        return pwr
    except NameError:
        pass


def get_power_state_data():
    """Return UPS state in a UI/API friendly form."""
    fault = True if get_check_power() else False
    if fault:
        text = _('FAULT')
        remaining = None
        if ups_sender is not None:
            remaining = ups_sender.status.get('countdown_remaining')
        if remaining is not None:
            message = _('Detected fault on power line!') + ' ' + countdown_label() + ': ' + format_seconds(remaining)
        else:
            message = _('Detected fault on power line!')
        css = 'fault'
    else:
        text = _('OK')
        message = _('Power line has restored OK')
        css = 'ok'

    return {
        'ups': text,
        'ups_state': text,
        'power_fault': fault,
        'state': 0 if fault else 1,
        'state_text': message,
        'countdown_remaining': remaining if fault else None,
        'state_class': css
    }


def format_seconds(seconds):
    seconds = max(0, int(seconds))
    minutes, sec = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return '{}:{:02d}:{:02d}'.format(hours, minutes, sec)
    return '{}:{:02d}'.format(minutes, sec)


def countdown_log_marker(seconds):
    seconds = max(0, int(seconds))
    if seconds <= 60:
        return seconds // COUNTDOWN_FINAL_LOG_STEP
    return seconds // COUNTDOWN_LOG_STEP


def read_log():
    """Read log data from json file."""

    try:
        with open(os.path.join(plugin_data_dir(), 'log.json')) as logf:
            return json.load(logf)
    except IOError:
        return []


def read_graph_log():
    """Read graph data from json file."""

    try:
        with open(os.path.join(plugin_data_dir(), 'graph.json')) as logf:
            return json.load(logf)
    except IOError:
        return []


def write_log(json_data):
    """Write data to log json file."""

    with open(os.path.join(plugin_data_dir(), 'log.json'), 'w') as outfile:
        json.dump(json_data, outfile)


def write_graph_log(json_data):
    """Write data to graph json file."""

    with open(os.path.join(plugin_data_dir(), 'graph.json'), 'w') as outfile:
        json.dump(json_data, outfile)


def update_log(status):
    """Update data in json files."""

    if ups_options['enable_log']:
        ### Data for log ###
        try:
            log_data = read_log()
        except:
            write_log([])
            log_data = read_log()

        from datetime import datetime 

        data = {'datetime': datetime_string()}
        data['date'] = str(datetime.now().strftime('%d.%m.%Y'))
        data['time'] = str(datetime.now().strftime('%H:%M:%S'))
        data['state'] = str(status)
      
        log_data.insert(0, data)
        if ups_options['log_records'] > 0:
            log_data = log_data[:ups_options['log_records']]
        write_log(log_data)

        ### Data for graph log ###
        try:
            graph_data = read_graph_log()
        except:
            create_default_graph()
            graph_data = read_graph_log()

        timestamp = int(time.time())

        try:
            state = graph_data[0]['balances']
            stateval = {'total': status}
            state.update({timestamp: stateval})
    
            write_graph_log(graph_data)
            log.info(NAME, _('Saving to log  files OK'))
        except:
            create_default_graph()

    if ups_options['en_sql_log']:
        try:
            from plugins.database_connector import execute_db, table_exists
            if not table_exists('upsmonitor'):
                sql = "CREATE TABLE IF NOT EXISTS upsmonitor (id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP, actual VARCHAR(3))"
                execute_db(sql, test=False, commit=False)
            # next insert data to table upsmonitor
            sql = "INSERT INTO `upsmonitor` (`actual`) VALUES ('%s')" % (status)
            execute_db(sql, test=False, commit=True)  # yes commit inserted data
            log.info(NAME, _('Saving to SQL database.'))
        except:
            log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
            pass

def create_default_graph():
    """Create default graph json file."""

    state = _('State')

    graph_data = [
       {"station": state, "balances": {}}
    ]
    write_graph_log(graph_data)
    log.debug(NAME, _('Creating default graph log files OK'))

################################################################################
# Web pages:                                                                   #
################################################################################


class settings_page(ProtectedPage):
    """Load an html page for entering USP adjustments."""

    def GET(self):
        global ups_sender

        qdict = web.input()
        delete = helpers.get_input(qdict, 'delete', False, lambda x: True)
        show = helpers.get_input(qdict, 'show', False, lambda x: True)
        delSQL = helpers.get_input(qdict, 'delSQL', False, lambda x: True)

        delfilter = helpers.get_input(qdict, 'delfilter', False, lambda x: True)

        if ups_sender is not None and 'dt_from' in qdict and 'dt_to' in qdict:
            verify_csrf(qdict)
            dt_from = qdict['dt_from']
            dt_to = qdict['dt_to']
            ups_options.__setitem__('dt_from', dt_from) #__setitem__(self, key, value)
            ups_options.__setitem__('dt_to', dt_to)     #__setitem__(self, key, value)

        if ups_sender is not None and show:
            raise web.seeother(plugin_url(log_page), True)

        if ups_sender is not None and delSQL:
            verify_csrf(qdict)
            try:
                from plugins.database_connector import execute_db
                sql = "DROP TABLE IF EXISTS `upsmonitor`"
                execute_db(sql, test=False, commit=False)  
                log.info(NAME, _('Deleting the upsmonitor table from the database.'))
            except:
                log.error(NAME, _('UPS plug-in') + ':\n' + traceback.format_exc())
                pass            

        return self.plugin_render.ups_adj(ups_options, ups_sender.status, log.events(NAME))

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        ups_options.web_update(qdict)

        if ups_sender is not None:
            ups_sender.update()
        raise web.seeother(plugin_url(settings_page), True)


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        return self.plugin_render.ups_adj_help()


class log_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        global ups_sender
        qdict = web.input()
        delete = helpers.get_input(qdict, 'delete', False, lambda x: True)
        delSQL = helpers.get_input(qdict, 'delSQL', False, lambda x: True)
        
        if ups_sender is not None and delete and ups_options['enable_log']:
           verify_csrf(qdict)
           write_log([])
           create_default_graph()
           log.info(NAME, _('Deleted all log files OK'))

        if ups_sender is not None and delSQL and ups_options['en_sql_log']:
            verify_csrf(qdict)
            try:
                from plugins.database_connector import execute_db
                sql = "DROP TABLE IF EXISTS `upsmonitor`"
                execute_db(sql, test=False, commit=False)  
                log.info(NAME, _('Deleting the upsmonitor table from the database.'))
            except:
                log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
                pass          

        return self.plugin_render.ups_adj_log(read_log(), read_sql_log(), ups_options)


class settings_json(ProtectedPage):
    """Returns plugin settings in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(ups_options)


class data_json(ProtectedPage):
    """Returns plugin data in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        data = get_power_state_data()
        data['label'] = ups_options['emlsubject']

        return json.dumps(data)


def read_sql_log():
    """Read log data from database file."""
    data = None

    try:
        from plugins.database_connector import execute_db
        sql = "SELECT * FROM upsmonitor ORDER BY id DESC"
        data = execute_db(sql, test=False, commit=False, fetch=True)
    except:
        log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
        pass

    return data


class log_json(ProtectedPage):
    """Returns data in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(read_log())


def read_graph_sql_log():
    """Read graph data from database file and convert it to json balance file."""
    data = []

    try:
        sql_data = read_sql_log()
        state = _('State')
 
        graph_data = [
            {"station": state, "balances": {}}
        ]

        if sql_data is not None:
            for row in sql_data:
                # row[0] is ID, row[1] is datetime, row[2] is state
                epoch = int(datetime.datetime.timestamp(row[1]))
            
                temp0 = graph_data[0]['balances']
                state = {'total': float(row[2])}
                temp0.update({epoch: state})

        data = graph_data

    except:
        log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
        pass

    return data


class graph_json(ProtectedPage):
    """Returns graph data in JSON format."""

    def GET(self):
        data = []
        try:
            from datetime import datetime
            qdict = web.input()

            dt_from_text = qdict.get('dt_from', ups_options['dt_from'])
            dt_to_text = qdict.get('dt_to', ups_options['dt_to'])

            dt_from = datetime.strptime(dt_from_text, '%Y-%m-%dT%H:%M') # from
            dt_to   = datetime.strptime(dt_to_text, '%Y-%m-%dT%H:%M')   # to

            epoch_time = datetime(1970, 1, 1)

            log_start = int((dt_from - epoch_time).total_seconds())
            log_end = int((dt_to - epoch_time).total_seconds())
 
            try:
                if ups_options['type_log'] == 0:
                    json_data = read_graph_log()
                if ups_options['type_log'] == 1:
                    json_data = read_graph_sql_log()
            except:
                json_data = []
                pass

            if len(json_data) > 0:
                for i in range(0, 1):
                    temp_balances = {}
                    for key in json_data[i]['balances']:
                        try:
                            find_key = int(key.encode('utf8'))                     # key is in unicode ex: u'1601347000' -> find_key is int number
                        except:
                            find_key = key   
                        if find_key >= log_start and find_key <= log_end:          # timestamp interval from <-> to
                            find_data = json_data[i]['balances'][key] 
                            temp_balances[key] = json_data[i]['balances'][key]

                    data.append({ 'station': json_data[i]['station'], 'balances': temp_balances })

        except:
            log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
            pass

        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(data)


class log_csv(ProtectedPage):  # save log file from web as csv file type
    """Simple Log API"""
    def GET(self):
        log_file = read_log()
        state = _('State')
        data = "Date/Time; Date; Time; " + state + "\n"

        for interval in log_file:
            data += '; '.join([
                interval['datetime'],
                interval['date'],
                interval['time'],
                '{}'.format(interval['state']),
            ]) + '\n'

        filestamp = time.strftime('%Y%m%d-%H%M%S')
        filename = 'log_{}_.csv'.format(filestamp)
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-type', 'text/csv') # https://developer.mozilla.org/en-US/docs/Web/HTTP/Basics_of_HTTP/MIME_types/Common_types
        web.header('Content-Disposition', 'attachment; filename="{}"'.format(filename))
        return data


class log_sql_csv(ProtectedPage):  # save log file from database as csv file type from web
    """Simple Log API"""
    def GET(self):
        data = []
        try:
            from plugins.database_connector import execute_db
            sql = "SELECT * FROM upsmonitor"
            log_file = execute_db(sql, test=False, commit=False, fetch=True)
            state = _('State')
            data = "ID; Date/Time; " + state + "\n"
            for interval in log_file:
                data += '; '.join([
                    '{}'.format(str(interval[0])),
                    '{}'.format(str(interval[1])),
                    '{}'.format(str(interval[2])),                   
                ]) + '\n'

        except:
            log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
            pass
        
        filestamp = time.strftime('%Y%m%d-%H%M%S')
        filename = 'log_{}_.csv'.format(filestamp)
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-type', 'text/csv') # https://developer.mozilla.org/en-US/docs/Web/HTTP/Basics_of_HTTP/MIME_types/Common_types
        web.header('Content-Disposition', 'attachment; filename="{}"'.format(filename))
        return data


class log_sql_json(ProtectedPage):
    """Returns data in JSON format from database file log."""

    def GET(self):
        data = []
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            data = json.dumps(read_sql_log())
        except:
            log.error(NAME, _('UPS plugin') + ':\n' + traceback.format_exc())
            pass
        return data


class ups_json(ProtectedPage):
    """Returns seconds ups state in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(get_power_state_data())
