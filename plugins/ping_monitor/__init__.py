# -*- coding: utf-8 -*-
# this plugin send ping to 1-3 address.

__author__ = 'Martin Pihrt' # www.pihrt.com

#todo restart
#todo log
#todo graf
#todo email

import json
import time
from random import randint
import datetime
import sys
import traceback
import os
import subprocess
import mimetypes

from threading import Thread, Lock

import web

from ospy import helpers
from ospy.options import options
from ospy.log import log, logEM
from plugins import PluginOptions, plugin_url, plugin_data_dir, get_runtime
from ospy.helpers import reboot, verify_csrf
from ospy.webpages import ProtectedPage
from ospy.helpers import datetime_string


NAME = 'Ping Monitor'
MENU =  _('Package: Ping Monitor')
LINK = 'settings_page'
PING_TIMEOUT = 2
MIN_PING_INTERVAL = 5
MIN_EMAIL_INTERVAL_HOURS = 1
ERROR_LOG_THROTTLE = 300

plugin_options = PluginOptions(
    NAME,
    {  'use_ping': False,
       'address_1': '8.8.8.8',         # Google.com
       'address_2': '217.31.204.130',  # CZ.NIC
       'address_3': '1.1.1.1',         # Cloudflare
       'label_1': 'google.com',        # label for address 1
       'label_2': 'cz.nic',            # label for address 2
       'label_3': 'cloudflare',        # label for address 3
       'ping_interval': 5,             # ping interval in second
       'ping_count': 3,                # for reboot (fault counter)
       'use_restart': False,
       'use_send_email': False,
       'send_interval': 24,
       'use_send_delete': False,
       'emlsubject':  _('Report from OSPy PING plugin'),
       'enable_log': False,
       'history': 0,                # selector for graph history
       'dt_from': '2024-01-01T00:00', # for graph history
       'dt_to': '2024-01-01T00:00',   # for graph history
       'eplug': 0,                  # email plugin type (email notifications or email notifications SSL)
    }
)

status = { }
_last_error_log = {}
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_cycle': 0,
    'last_error': 0,
    'last_error_message': '',
}


def log_ping_problem(key, message):
    now = time.time()
    last = _last_error_log.get(key, 0)
    if now - last >= ERROR_LOG_THROTTLE:
        _last_error_log[key] = now
        log.error(NAME, message)


def ping_interval_ms():
    try:
        return max(MIN_PING_INTERVAL, int(plugin_options['ping_interval'])) * 1000
    except Exception:
        return MIN_PING_INTERVAL * 1000


def email_interval_ms():
    try:
        return max(MIN_EMAIL_INTERVAL_HOURS, int(plugin_options['send_interval'])) * 3600000
    except Exception:
        return MIN_EMAIL_INTERVAL_HOURS * 3600000
################################################################################
# Main function loop:                                                          #
################################################################################

class Sender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

        global status

        millis = int(round(time.time() * 1000))

        status['ping1']  = 0
        status['ping2']  = 0
        status['ping3']  = 0
        status['last_ping1'] = 0
        status['last_ping2'] = 0
        status['last_ping3'] = 0
        status['state'] = "-"
        status['ERR_diff'] = int(round(time.time() * 1000))
        status['OK_diff'] = int(round(time.time() * 1000))
        status['now_run'] = True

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
        if self._stop_event.wait(randint(3, 10)):
            return  # Sleep some time to prevent printing before startup information

        last_email_millis = 0    # timer for sending e-mails (ms)
        last_ping_millis  = 0    # timer for sending ping (ms)
        fault_counter     = 0    # counter for restart device
        en_log = False           # enable for update log
        en_fault = False         # enable count in ping counter

        while not self._stop_event.is_set():
            email_interval = email_interval_ms()
            ping_interval  = ping_interval_ms()

            try:
                if plugin_options['use_ping']: 
                    millis = int(round(time.time() * 1000))           # actual time in ms

                    if(millis - last_ping_millis) >= ping_interval:   # is time for pinging?
                        last_ping_millis = millis
                        if plugin_options['address_1'] != '':
                            if ping_ip(plugin_options['address_1']):
                                if status['last_ping1'] != 1:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_1']) + ' ' +  _('is available.'))
                                status['ping1'] = 1
                            else:
                                if status['last_ping1'] != 0:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_1']) + ' ' +  _('is not available.'))
                                status['ping1'] = 0
                        else:
                            status['ping1'] = 0

                        if plugin_options['address_2'] != '':
                            if ping_ip(plugin_options['address_2']):
                                if status['last_ping2'] != 1:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_2']) + ' ' +  _('is available.'))
                                status['ping2'] = 1
                            else:
                                if status['last_ping2'] != 0:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_2']) + ' ' +  _('is not available.'))
                                status['ping2'] = 0
                        else:
                            status['ping2'] = 0

                        if plugin_options['address_3'] != '':
                            if ping_ip(plugin_options['address_3']) and plugin_options['address_3']!='':
                                if status['last_ping3'] != 1:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_3']) + ' ' +  _('is available.'))
                                status['ping3'] = 1
                            else:
                                if status['last_ping3'] != 0:
                                    log.info(NAME, datetime_string() + ' ' + str(plugin_options['address_3']) + ' ' +  _('is not available.'))
                                status['ping3'] = 0
                        else:
                            status['ping3'] = 0

                        if status['ping1'] == 0 and status['ping2'] == 0 and status['ping3'] == 0:
                            status['state'] = "ERROR"
                            en_fault = True
                        else:
                            status['state'] = "-"

                        with health_lock:
                            health_state['last_cycle'] = time.time()
                            health_state['last_error_message'] = ''

                        if status['ping1'] != status['last_ping1']:
                            status['last_ping1'] = status['ping1']
                            en_log = True

                        if status['ping2'] != status['last_ping2']:
                            status['last_ping2'] = status['ping2']
                            en_log = True

                        if status['ping3'] != status['last_ping3']:
                            status['last_ping3'] = status['ping3'] 
                            en_log = True

                        if en_log:                              # is change?
                            en_log = False                      # only if changed
                            if plugin_options['enable_log']:    # is logging?
                                update_log()                    # saving to log

                            if en_fault:
                                en_fault = False
                                fault_counter += 1

                            if plugin_options['use_restart']:   # is enabled restarting?
                                if fault_counter >= plugin_options['ping_count']:  # is fault counter ready to restart?
                                    fault_counter = 0
                                    log.error(NAME, _('Ping has fault. Restarting system!'))
                                    reboot(True)                # Linux HW software reboot


                    if plugin_options['use_send_email']: 
                        if(millis - last_email_millis) >= email_interval:   # is time for sending e-mail?
                            last_email_millis = millis
                            log_file = os.path.join(plugin_data_dir(), 'log.json')
                            log_csv_file = os.path.join(plugin_data_dir(), 'log.csv')
                            log_exists = os.path.exists(log_file)
                            log_csv_exists = os.path.exists(log_csv_file)
                            if log_exists:
                                create_csv_file()
                            if log_csv_exists:
                                try:
                                    from plugins.email_notifications import try_mail
                                    Subject = plugin_options['emlsubject']
                                    Message =  _('Ping Monitor send statistics at the day and time') + ': ' + datetime_string()
                                    try_mail = None
                                    if plugin_options['eplug']==0: # email_notifications
                                        from plugins.email_notifications import try_mail
                                    if plugin_options['eplug']==1: # email_notifications SSL
                                        from plugins.email_notifications_ssl import try_mail    
                                    if try_mail is not None:
                                        try_mail(Message, Message, log_csv_file, subject=plugin_options['emlsubject']) # try_mail(text, logtext, attachment=None, subject=None)

                                    if plugin_options['use_send_delete']:           # delete all logs after sending email
                                        write_log([])
                                        create_default_graph()
                                        os.remove(log_csv_file)

                                except Exception:
                                    log_ping_problem('send_email', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])

                self._sleep(1)

            except Exception:
                message = traceback.format_exc().splitlines()[-1]
                with health_lock:
                    health_state['last_error'] = time.time()
                    health_state['last_error_message'] = message
                log_ping_problem('run_loop', _('Ping Monitor plug-in') + ': ' + message)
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


def health():
    """Return worker and monitored-address availability for diagnostics."""
    with health_lock:
        state = dict(health_state)
    worker_running = sender is not None and sender.is_alive()
    configured = [
        (str(plugin_options['address_1']).strip(), status.get('ping1', 0)),
        (str(plugin_options['address_2']).strip(), status.get('ping2', 0)),
        (str(plugin_options['address_3']).strip(), status.get('ping3', 0)),
    ]
    configured = [(address, value) for address, value in configured if address]
    available = sum(1 for address, value in configured if value == 1)
    details = {
        _('Worker thread'): _('Running') if worker_running else _('Stopped'),
        _('Monitoring enabled'): _('Yes') if plugin_options['use_ping'] else _('No'),
        _('Configured addresses'): len(configured),
        _('Available addresses'): available,
        _('Last completed check'): (
            datetime_string(time.localtime(state['last_cycle']))
            if state['last_cycle'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not worker_running:
        return {
            'status': 'error',
            'summary': _('Ping Monitor worker is not running.'),
            'details': details,
        }
    if state['last_error'] and state['last_error'] >= state['last_cycle']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if not plugin_options['use_ping']:
        return {
            'status': 'unknown',
            'summary': _('Ping monitoring is disabled.'),
            'details': details,
        }
    if not state['last_cycle']:
        return {
            'status': 'unknown',
            'summary': _('Ping Monitor is waiting for its first check.'),
            'details': details,
        }
    if available == 0:
        return {
            'status': 'error',
            'summary': _('None of the configured addresses is available.'),
            'details': details,
        }
    if available < len(configured):
        return {
            'status': 'warning',
            'summary': _('Some configured addresses are not available.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('All configured addresses are available.'),
        'details': details,
    }


def ping_ip(current_ip_address):
    try:
        output = subprocess.check_output(['ping', '-c', '1', current_ip_address], universal_newlines=True, timeout=PING_TIMEOUT)
        if 'unreachable' in output:
            return False
        else:
            return True
    except Exception:
        return False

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
    try:
        with open(os.path.join(plugin_data_dir(), 'log.json'), 'w') as outfile:
            json.dump(json_data, outfile)
    except:
        log_ping_problem('write_log', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])

def write_graph_log(json_data):
    """Write data to graph json file."""
    try:
        with open(os.path.join(plugin_data_dir(), 'graph.json'), 'w') as outfile:
            json.dump(json_data, outfile)
    except:
        log_ping_problem('write_graph_log', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])

def two_digits(n):
    return '%02d' % int(n)

def convertMillis(millis):
    seconds=(millis/1000)%60
    minutes=(millis/(1000*60))%60
    hours=(millis/(1000*60*60))%24
    return "{0}:{1}:{2}".format(two_digits(hours), two_digits(minutes), two_digits(seconds))

def update_log():
    """Update data in json files.""" 
    global status

    ### Data for log ###
    try:
        log_data = read_log()
    except:
        write_log([])
        log_data = read_log()

    from datetime import datetime 

    data = {'date': datetime.now().strftime('%d.%m.%Y')}
    data['time'] = datetime.now().strftime('%H:%M:%S')
    data['ping1'] = str(status['last_ping1'])
    data['ping2'] = str(status['last_ping2'])
    data['ping3'] = str(status['last_ping3'])
    data['state'] = str(status['state'])

    if status['state'] == "ERROR":
        status['ERR_diff'] = int(round(time.time() * 1000))           # actual time in ms
        data['time_dif'] = -1
    else:
        status['OK_diff'] = int(round(time.time() * 1000))            # actual time in ms
        time_dif = status['OK_diff'] - status['ERR_diff']

        if not status['now_run']:                                     # blocking save diff time after plugin started
            if status['last_ping1']=="1" or status['last_ping2']=="1" or status['last_ping3']=="1":
                status['ERR_diff'] = int(round(time.time() * 1000))   # if any check is ok > remove time outage 
            data['time_dif'] = time_dif
        else:
            data['time_dif'] = -1

        status['now_run'] = False

    log_data.insert(0, data)

    try:
        write_log(log_data)
    except:
        write_log([])

    ### Data for graph ###
    try:
        graph_data = read_graph_log()
    except:
        create_default_graph()
        graph_data = read_graph_log()

    timestamp = int(time.time())

    try:
        if plugin_options['address_1'] != '': 
            ping1 = graph_data[0]['balances']
            ping1val = {'total': status['last_ping1']}
            ping1.update({timestamp: ping1val})

        if plugin_options['address_2'] != '': 
            ping2 = graph_data[1]['balances']
            ping2val = {'total': status['last_ping2']}
            ping2.update({timestamp: ping2val})

        if plugin_options['address_3'] != '': 
            ping3 = graph_data[2]['balances']
            ping3val = {'total': status['last_ping3']}
            ping3.update({timestamp: ping3val})

        write_graph_log(graph_data)
        log.info(NAME, _('Saving to log files OK.'))
    except:
        create_default_graph()


def create_default_graph():
    """Create default graph json file."""
    if plugin_options['address_1'] != '':
        ping1 = "IP1: " + plugin_options['address_1']
    else:
        ping1 = ""
    if plugin_options['address_2'] != '':
        ping2 = "IP2: " + plugin_options['address_2']
    else:
        ping2 = ""
    if plugin_options['address_3'] != '':
        ping3 = "IP3: " + plugin_options['address_3']
    else:
        ping3 = ""

    graph_data = [
       {"station": ping1, "balances": {}},
       {"station": ping2, "balances": {}},
       {"station": ping3, "balances": {}}
    ]
    write_graph_log(graph_data)
    log.info(NAME, _('Deleted all log files OK'))


def create_csv_file():
    try:
        import csv

        log_csv_file = os.path.join(plugin_data_dir(), 'log.csv')

        with open(log_csv_file, 'w') as csv_write:
            fieldnames = ['Date', 'Time', 'IP1', 'IP2', 'IP3', 'STATE', 'OUTAGE']
            writer = csv.DictWriter(csv_write, fieldnames=fieldnames)
            writer.writeheader()

            log_records = read_log()
            for record in log_records:
                data = {'Date':  record['date']}
                data['Time']   = record['time']
                data['IP1']    = record['ping1']
                data['IP2']    = record['ping2']
                data['IP3']    = record['ping3']
                data['STATE']  = record['state']
                if record['time_dif'] > 1:
                    if record['time_dif'] < 86400000:
                        data['OUTAGE']  = convertMillis(record['time_dif'])
                    else:
                        data['OUTAGE'] = '> 24 hours'
                else:
                    data['OUTAGE'] = ''

                writer.writerow(data)

    except Exception:
        log_ping_problem('create_csv', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for entering adjustments."""

    def GET(self):
        try:
            global sender, status

            qdict  = web.input()
            delete = helpers.get_input(qdict, 'delete', False, lambda x: True)
            show = helpers.get_input(qdict, 'show', False, lambda x: True)

            if sender is not None and delete:
                verify_csrf(qdict)
                write_log([])
                create_default_graph()
                log_csv_file = os.path.join(plugin_data_dir(), 'log.csv')
                log_csv_exists = os.path.exists(log_csv_file)
                if log_csv_exists:
                    os.remove(log_csv_file)

                raise web.seeother(plugin_url(settings_page), True)

            if sender is not None and 'history' in qdict:
                history = qdict['history']
                plugin_options.__setitem__('history', int(history))

            if sender is not None and show:
                raise web.seeother(plugin_url(log_page), True)

            return self.plugin_render.ping_monitor(plugin_options, log.events(NAME))

        except:
            log.error(NAME, _('Ping Monitor plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('ping_monitor -> settings_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            qdict = web.input()
            verify_csrf(qdict)
            plugin_options.web_update(qdict)

            if sender is not None:
                sender.update()

            if not plugin_options['use_ping']:
                log.clear(NAME)
                log.info(NAME, _('Ping monitor is disabled.'))

            log.info(NAME, _('Options has updated.'))
            raise web.seeother(plugin_url(settings_page), True)

        except:
            log.error(NAME, _('Ping Monitor plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('ping_monitor -> settings_page POST')
            return self.core_render.notice('/', msg)


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.ping_monitor_help()
        except:
            log.error(NAME, _('Ping Monitor plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('ping_monitor -> help_page GET')
            return self.core_render.notice('/', msg)


class log_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.ping_monitor_log(read_log(), plugin_options)
        except:
            log.error(NAME, _('Ping Monitor plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('ping_monitor -> log_page GET')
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


class data_json(ProtectedPage):
    """Returns plugin data in JSON format."""

    def GET(self):
        global status
        data = {}

        try:
            web.header('Access-Control-Allow-Origin', '*')
            web.header('Content-Type', 'application/json')
            ping1 = "IP1: " + plugin_options['address_1']
            ping2 = "IP2: " + plugin_options['address_2']
            ping3 = "IP3: " + plugin_options['address_3']
            ping1_state = status['last_ping1']
            ping2_state = status['last_ping2']
            ping3_state = status['last_ping3']

            data =  {
                'ping1': ping1,
                'ping2': ping2,
                'ping3': ping3,
                'ping1_state': ping1_state,
                'ping2_state': ping2_state,
                'ping3_state': ping3_state,
                'label': plugin_options['emlsubject'],
            }

            return json.dumps(data)
        except:
            return data

class log_json(ProtectedPage):
    """Returns data in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            return json.dumps(read_log())
        except:
            return {}


class graph_json(ProtectedPage):
    """Returns graph data in JSON format."""

    def GET(self):
        data = []
        try:
            qdict = web.input()
            if 'dt_from' in qdict and 'dt_to' in qdict:
                dt_from = datetime.datetime.strptime(qdict['dt_from'], '%Y-%m-%dT%H:%M')
                dt_to = datetime.datetime.strptime(qdict['dt_to'], '%Y-%m-%dT%H:%M')
                epoch_time = datetime.datetime(1970, 1, 1)
                log_start = int((dt_from - epoch_time).total_seconds())
                log_end = int((dt_to - epoch_time).total_seconds())
                json_data = read_graph_log()

                if len(json_data) > 0:
                    for i in range(0, 3):
                        temp_balances = {}
                        for key in json_data[i]['balances']:
                            try:
                                find_key = int(key.encode('utf8'))
                            except:
                                find_key = key
                            if find_key >= log_start and find_key <= log_end:
                                temp_balances[key] = json_data[i]['balances'][key]
                        data.append({ 'station': json_data[i]['station'], 'balances': temp_balances })

                web.header('Access-Control-Allow-Origin', '*')
                web.header('Content-Type', 'application/json')
                return json.dumps(data)

            epoch = datetime.date(1970, 1, 1)                                      # first date
            current_time  = datetime.date.today()                                  # actual date

            if plugin_options['history'] == 0:                                     # without filtering
                web.header('Access-Control-Allow-Origin', '*')
                web.header('Content-Type', 'application/json')
                return json.dumps(read_graph_log())

            if plugin_options['history'] == 1:
                check_start  = current_time - datetime.timedelta(days=1)           # actual date - 1 day
            if plugin_options['history'] == 2:
                check_start  = current_time - datetime.timedelta(days=7)           # actual date - 7 day (week)
            if plugin_options['history'] == 3:
                check_start  = current_time - datetime.timedelta(days=30)          # actual date - 30 day (month)
            if plugin_options['history'] == 4:
                check_start  = current_time - datetime.timedelta(days=365)         # actual date - 365 day (year)

            log_start = int((check_start - epoch).total_seconds())                 # start date for log in second (timestamp)

            json_data = read_graph_log()

            if len(json_data) > 0:
                for i in range(0, 3):                                              # 0 = ping 1, 1 = ping 2, 2 = ping 3
                    temp_balances = {}
                    for key in json_data[i]['balances']:
                        find_key =  int(key.encode('utf8'))                        # key is in unicode ex: '1601347000' -> find_key is int number
                        if find_key >= log_start:                                  # timestamp interval 
                            temp_balances[key] = json_data[i]['balances'][key]
                    data.append({ 'station': json_data[i]['station'], 'balances': temp_balances })

            web.header('Access-Control-Allow-Origin', '*')
            web.header('Content-Type', 'application/json')
            return json.dumps(data)

        except:
            log_ping_problem('graph_json', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
            return data


class log_csv(ProtectedPage):  # save log file from web as csv file type
    """Simple Log API"""

    def GET(self):
        try:
            data = "Date; Time; IP1 ({}); IP2 ({}); IP3 ({}); State; Outage \n".format(plugin_options['address_1'], plugin_options['address_2'], plugin_options['address_3'])
            log_file = read_log()
            for interval in log_file:
                data += '; '.join([
                    interval['date'],
                    interval['time'],
                    '{}'.format(interval['ping1']),
                    '{}'.format(interval['ping2']),
                    '{}'.format(interval['ping3']),
                    '{}'.format(interval['state']),
                    '{}'.format(convertMillis(interval['time_dif']) if interval['time_dif'] > 1 else ''),
                ]) + '\n'

            content = mimetypes.guess_type(os.path.join(plugin_data_dir(), 'log.json')[0])
            web.header('Access-Control-Allow-Origin', '*')
            web.header('Content-type', content) 
            web.header('Content-Disposition', 'attachment; filename="log.csv"')
            return data

        except:
            log_ping_problem('log_csv', _('Ping Monitor plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('ping_monitor -> log_csv GET')
            return self.core_render.notice('/', msg)

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(health_state, ('last_cycle', 'last_error'), health_lock)
    return snapshot('ping_monitor', enabled=plugin_options.get('use_ping', False), running=alive(sender), state=state,
                    data=select(status, ('ping1', 'ping2', 'ping3', 'rtt1', 'rtt2', 'rtt3', 'ping_1', 'ping_2', 'ping_3')), measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='All three cached server reachability flags and last polling/error timestamps; no new pings or restart.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
