# !/usr/bin/env python3
# -*- coding: utf-8 -*-

__author__ = 'Martin Pihrt'

import web                                                       # Framework web.py
import json                                                      # For working with json file
import traceback                                                 # For Errors listing via callback where the event occurred
import time                                                      # For working with time, see the def _sleep function
import uuid
import re
import socket
import atexit
import ssl
import datetime
from datetime import timedelta

from threading import Thread, Timer, Lock                       # For use a separate thread in which the plugin is running

import plugins as plugin_manager                                 # For checking whether optional plugins are running
from plugins import PluginOptions, plugin_url, get_runtime       # For access to settings and address
from ospy.log import log                                         # For events logs printing (debug, error, info)
from ospy.helpers import datetime_string                         # For using date time in events logs
from ospy.helpers import is_fqdn, verify_csrf                    # Fully qualified domain name
from ospy.helpers import stop_onrain                             # For rain delay timer
from ospy.webpages import ProtectedPage                          # For check user login permissions
from ospy.webpages import showInFooter                           # Enable plugin to display readings in UI footer
from ospy.programs import programs
from ospy.stations import stations
from ospy.runonce import run_once
from ospy.inputs import inputs
from ospy.options import options, rain_blocks                    # OSPy options (system name...), rain blocking
from ospy.version import ver_str, ver_date                       # OSPy system version (ex: 3.0.65) and date (ex: 2024)

from blinker import signal                                       # To receive station notifications

################################################################################
# Plugin name, translated name, link for web page in init, plugin options      #
################################################################################
NAME = 'Home Assistant'                                          # The unique name of the plugin listed in the plugin manager
MENU =  _('Package: MQTT Home Assistant')                        # The name of the plugin that will be visible in the running plugins tab and will be translated
LINK = 'settings_page'                                           # The default webpage when loading the plugin will be the settings page class
MQTT_CONNECT_TIMEOUT = 10
MQTT_RECONNECT_MIN_DELAY = 5
MQTT_RECONNECT_MAX_DELAY = 120
ERROR_LOG_THROTTLE = 300

plugin_options = PluginOptions(
    NAME,
    {
        'use_tls': False,                                        # MQTT with SSL
        'use_mqtt_log': True,   
        'use_footer': False,                                     # Show data from plugin in footer on home page
        'mqtt_broker_host': '192.168.88.118',                    # Ex: localhost 
        'mqtt_broker_port': 1883,                                # Default: 1883
        'mqtt_user_name': 'user',                                # Ex: user admin in mqtt Mosquitto broker
        'mqtt_user_password': 'passwd',                          # Ex: pass 1234 in mqtt Mosquitto broker
        'mqtt_hass_topic': options.name,                         # Default: System name
        'hass_ospy_name': options.name,                          # Default: System name
        'mqtt_hass_discovery_topic_prefix': 'homeassistant',     # Default: homeassistant
        'hass_uuid': hex(uuid.getnode()),                        # Unique identifier used as prefix for MQTT Discovery by HASS. UUID based on the network adapter MAC address
        'hass_ospy_fqdn': '',                                    # Default: auto detect
        'hass_device_is_station_name': True,                     # Default: uncheck
        'measurement_refresh_interval': 30,                      # Default: 30 seconds (refresh measuring data. Ex: from air temp humi plugin)
        'ext_ds1-6': True,                                       # Including temperature sensors DS1 to DS6 from the temperature and humidity monitor extension 
        'ext_ds_errors': True,                                   # Send DS error values such as -127 to Home Assistant
        'ext_dht': False,                                        # Including temperature/humidity sensors DHT from the temperature and humidity monitor extension
        'ext_water_sonic': False,                                # Including water level from the water tank (sonic) monitor extension
        'ext_water_current': True                                # Including water level from the water tank (tanks with current loop) monitor extension
    })

mqtt = None
_client = None
_subscriptions = {}
_is_connected = False
_last_error_log = {}
_signal_receivers = []
_health_lock = Lock()
_health_state = {
    'started': 0,
    'last_connected': 0,
    'last_disconnected': 0,
    'last_publish': 0,
    'last_discovery': 0,
    'last_error': 0,
    'last_error_message': '',
}
runtime = get_runtime()


def plugin_is_running(module):
    try:
        return module in plugin_manager.running()
    except Exception:
        return False

slugify_is_installed = False
try:
    import slugify as unicode_slug                              # python-slugify package
    slugify_is_installed = True
except ImportError:
    pass

mqtt_is_installed = False
try:
    import paho.mqtt.client as paho
    from paho import mqtt
    mqtt_is_installed = True
except ImportError:
    pass


def log_hass_problem(key, message):
    now = time.time()
    with _health_lock:
        _health_state['last_error'] = now
        _health_state['last_error_message'] = str(message).splitlines()[-1]
    last = _last_error_log.get(key, 0)
    if now - last >= ERROR_LOG_THROTTLE:
        _last_error_log[key] = now
        log.error(NAME, message)


def safe_publish(client, topic, payload='', qos=0, retain=True):
    if client is None or not topic:
        return False
    try:
        result = client.publish(topic, payload, qos=qos, retain=retain)
        rc = getattr(result, 'rc', 0)
        if int(rc) != 0:
            log_hass_problem(
                'publish_result',
                _('MQTT Home Assistant publish failed') + ': {}'.format(rc)
            )
            return False
        with _health_lock:
            _health_state['last_publish'] = time.time()
            _health_state['last_error_message'] = ''
        return True
    except Exception:
        log_hass_problem('publish', _('MQTT Home Assistant publish failed') + ': ' + traceback.format_exc().splitlines()[-1])
        return False




################################################################################
# Main function loop:                                                          #
################################################################################
class Sender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event
        self.client = None
        self.devices = None
        self.sensors_temp_humi_ds = None
        self.sensors_tanks = None
        self._sleep_time = 0
        self.start()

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
        in_footer = None
        if plugin_options['use_footer']:
            in_footer = showInFooter()                            # Instantiate class to enable data in footer
            in_footer.button = 'mqtt_home_assistant/settings'     # Button redirect on footer
            in_footer.label =  _('MQTT Home Assistant')           # Label on footer
      
        if not self._stop_event.is_set():
            try:
                log.clear(NAME)
                if mqtt_is_installed:
                    self.client = get_client()
                    log.info(NAME, _('Plugin is started.'))
                    atexit.register(on_restart)
                    if not self._stop_event.is_set():
                        discovery_publish()
                    if self._stop_event.is_set():
                        disconnect_device_signals()

                if self.client:
                    msg = _('Client OK')
                elif self.client is None:
                    msg = _('Client not ready!')
                else:
                    msg = ''
                if plugin_options['use_footer']:
                    if in_footer is not None:
                        in_footer.val = msg.encode('utf8').decode('utf8')

            except Exception:
                log_hass_problem('startup', _('MQTT Home Assistant') + ': ' + traceback.format_exc().splitlines()[-1])
                
        while not self._stop_event.is_set():                                                    # main data update loop, with addition to signals
            try:
                if self.sensors_temp_humi_ds is not None:
                    update_temp_humi_ds(self.sensors_temp_humi_ds)                              # update air temp plugin only if devices exist
                if self.sensors_tanks is not None:
                    update_tank_level(self.sensors_tanks)                                       # update water tank plugin only if devices exist
                self._sleep(plugin_options['measurement_refresh_interval'])
            except Exception:
                log_hass_problem('update_loop', _('MQTT Home Assistant') + ': ' + traceback.format_exc().splitlines()[-1])

sender = None


################################################################################
# MQTT Client                                                                  #
################################################################################
def on_message(client, userdata, msg):
    """ Callback for MQTT data recieved """
    global _subscriptions
    if not msg.topic in _subscriptions:
        log.clear(NAME)
        log.info(NAME, _('Message on topic:') + '{}'.format(msg.topic))
    else:
        for cb, data in _subscriptions[msg.topic]:
            cb(client, msg, data)

def on_log(client, userdata, level, buf):
    log.debug(NAME, datetime_string() + ' log: {}'.format(buf))

def on_connect(client, userdata, flags, rc, properties=None):
    global _is_connected
    try:
        connected = int(rc) == 0
    except (TypeError, ValueError):
        connected = str(rc).lower() in ('0', 'success')
    _is_connected = connected
    if not connected:
        log_hass_problem(
            'connect_result',
            _('MQTT connection failed') + ': {}'.format(rc)
        )
        return
    with _health_lock:
        _health_state['last_connected'] = time.time()
        _health_state['last_error_message'] = ''
    for topic in list(_subscriptions):
        client.subscribe(topic, 0)


def on_disconnect(client, userdata, *args):
    global _is_connected
    _is_connected = False
    with _health_lock:
        _health_state['last_disconnected'] = time.time()


def get_client():
        global _client
        try:
            # using MQTT version 5 here, for 3.1.1: MQTTv311, 3.1: MQTTv31
            # userdata is user defined data of any type, updated by user_data_set()
            # client_id is the given name of the client
            _client = paho.Client(client_id=options.name)  # Use system name as client ID
            _client.on_connect = on_connect
            _client.on_disconnect = on_disconnect
            _client.on_message = on_message
            if plugin_options['use_mqtt_log']:
                _client.on_log = on_log                    # debug MQTT communication log
            _client.reconnect_delay_set(min_delay=MQTT_RECONNECT_MIN_DELAY, max_delay=MQTT_RECONNECT_MAX_DELAY)
            if plugin_options['use_tls']:
                _client.tls_set(tls_version=mqtt.client.ssl.PROTOCOL_TLSv1_2,
                                ciphers=None, 
                                certfile=None,
                                keyfile=None,
                                )
                _client.tls_insecure_set(False)
            log.clear(NAME)
            log.info(NAME, datetime_string() + ' ' + _('Connecting to broker') + '...')
            _client.username_pw_set(plugin_options['mqtt_user_name'], plugin_options['mqtt_user_password'])
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(MQTT_CONNECT_TIMEOUT)
            try:
                _client.connect(plugin_options['mqtt_broker_host'], int(plugin_options['mqtt_broker_port']), 60)
            finally:
                socket.setdefaulttimeout(old_timeout)
            _client.loop_start()
            log.info(NAME, datetime_string() + ' ' + _('OK'))
            return _client

        except Exception as e:
            log_hass_problem('client_init', _('Plugin could not initalize client:') + '{}'.format(e))
            return None


def subscribe(topic, callback, data, qos=0):
    """ Subscribes to a topic with the given callback """
    global _subscriptions, _is_connected
    client = _mqtt_client()
    if client:
        if topic not in _subscriptions:
            _subscriptions[topic] = [(callback, data)]
            if _is_connected:
                client.subscribe(topic, qos)
            log.debug(NAME, datetime_string() + ' ' + _('Subscribe topic') + ': ' + str(topic))
        else:
            _subscriptions[topic].append((callback, data))
            log.debug(NAME, datetime_string() + ' ' + _('Append topic callback') + ': ' + str((callback, data)))


def unsubscribe(topic):
    """ Unsubscribes to a topic """
    global _subscriptions
    client = _mqtt_client()
    if client:
        if topic in _subscriptions:
            del _subscriptions[topic]
            client.unsubscribe(topic)


def on_restart():
    global sender, _is_connected
    if sender is not None:
        if sender.client is not None:
            try:
                sender.client.disconnect()
                sender.client.loop_stop()
            except Exception:
                log_hass_problem('restart', _('MQTT Home Assistant') + ': ' + traceback.format_exc().splitlines()[-1])
            sender.client = None
        _is_connected = False


def is_connected():
    """Check if MQTT client is connected"""
    global _is_connected
    return _is_connected

################################################################################
# Helper functions:                                                            #
################################################################################
def _mqtt_client():
    if sender is not None:
        return sender.client
    return None


def start():
    global sender
    if sender is None:
        with _health_lock:
            _health_state['started'] = time.time()
            _health_state['last_error_message'] = ''
        sender = Sender()
        runtime.register_thread(sender)


def stop():
    global sender, _client, _is_connected
    worker = sender
    if worker is not None:
        worker.stop()
    remove_hass_ospy()
    disconnect_device_signals()
    client = worker.client if worker is not None else _client
    if client is not None:
        try:
            client.disconnect()
            client.loop_stop()
        except Exception:
            log_hass_problem('stop_client', _('MQTT Home Assistant') + ': ' + traceback.format_exc().splitlines()[-1])
    if worker is not None:
        worker.client = None
        worker.join(5)
        disconnect_device_signals()
        if sender is worker and not worker.is_alive():
            sender = None
    _client = None
    _is_connected = False
    _subscriptions.clear()
    try:
        atexit.unregister(on_restart)
    except Exception:
        pass


def health():
    """Return MQTT connection, discovery, receiver and publishing state."""
    with _health_lock:
        state = dict(_health_state)
    worker_alive = sender is not None and sender.is_alive()
    client_ready = sender is not None and sender.client is not None
    device_count = len(sender.devices or []) if sender is not None else 0
    sensor_count = (
        len(sender.sensors_temp_humi_ds or []) + len(sender.sensors_tanks or [])
        if sender is not None else 0
    )
    details = {
        _('Worker thread'): _('Running') if worker_alive else _('Stopped'),
        _('Broker'): '{}:{}'.format(
            plugin_options['mqtt_broker_host'], plugin_options['mqtt_broker_port']
        ),
        _('MQTT client'): _('Running') if client_ready else _('Stopped'),
        _('Signal receivers'): len(_signal_receivers),
        _('Subscribed topics'): len(_subscriptions),
        _('Discovery devices'): device_count,
        _('Discovery sensors'): sensor_count,
    }
    for key, label in (
        ('last_connected', _('Last connected')),
        ('last_disconnected', _('Last disconnected')),
        ('last_publish', _('Last publish')),
        ('last_discovery', _('Last discovery update')),
    ):
        if state[key]:
            details[label] = datetime_string(time.localtime(state[key]))
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    updated = max(
        state['started'],
        state['last_connected'],
        state['last_disconnected'],
        state['last_publish'],
        state['last_discovery'],
        state['last_error'],
    )
    if not slugify_is_installed:
        return {
            'status': 'error',
            'summary': _('Error: slugify not installed. Install it to system. sudo apt install python3-slugify.'),
            'details': details,
            'updated': updated,
        }
    if not mqtt_is_installed:
        return {
            'status': 'error',
            'summary': _('Error: paho-mqtt is not installed. Install it to system. sudo apt install python3-paho-mqtt.'),
            'details': details,
            'updated': updated,
        }
    if not worker_alive:
        return {
            'status': 'error',
            'summary': _('MQTT Home Assistant worker is stopped.'),
            'details': details,
            'updated': updated,
        }
    if _is_connected:
        return {
            'status': 'ok',
            'summary': _('Connected to broker.'),
            'details': details,
            'updated': updated,
        }
    if state['last_error_message']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
            'updated': updated,
        }
    return {
        'status': 'warning',
        'summary': _('Disconnected from broker!'),
        'details': details,
        'updated': updated,
    }


def mobile_status():
    result = health()
    return {'status': result.get('status', 'unknown'),
            'title': _('Home Assistant'), 'summary': result.get('summary', ''),
            'updated': datetime_string()}


def mobile_cards(**_kwargs):
    result = health()
    hidden = (_('Broker'),)
    metrics = [
        {'id': 'mqtt_{}'.format(index), 'label': label,
         'value': value, 'unit': ''}
        for index, (label, value) in enumerate(result.get('details', {}).items())
        if label not in hidden
    ]
    return [{'id': 'mqtt_status', 'kind': 'metrics',
             'title': _('Home Assistant connection'), 'metrics': metrics}]


def get_local_ip(destination='10.255.255.255'):
    """ Return the interface ip to a destination server """
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # does not even have to be reachable
        s.connect((destination, 1))
        ip = s.getsockname()[0]
    except Exception:
        ip = '127.0.0.1'
    finally:
        s.close()
    return ip


def ospy_web_url(host=None):
    """ Return OSPy web server URL """
    # First:  Valid host setting
    if not is_fqdn(host):
        # Second: System hostname
        host = socket.getfqdn()
        if not is_fqdn(host):
            # Third : System IP used to connect with MQTT broker
            host = get_local_ip(plugin_options['mqtt_broker_host'])
    if not host:
        return None

    # Format web server URL according to OSPy port
    if options.use_ssl:
        return 'https://' + host + ':' + str(options.web_port)
    else:
        return 'http://' + host + ':' + str(options.web_port)


def mqtt_topic_slugify(text):
    """ Slugify a given text to a valid MQTT topic """
    # Apply good practice MQTT topic format
    # - Translate Unicode to ASCII characters keep case
    # - No Unicode space between words use "_"
    # - No MQTT level wildcards (#, +). Not supported by OSPy base MQTT plugin
    # - No leading and trailing forward slash and spaces
    if text == '':
        return ''
    regex_pattern = r"[^-a-zA-Z0-9_/]+"
    slug = unicode_slug.slugify(text, separator="_", regex_pattern=regex_pattern)
    slug = slug.lstrip("/_").rstrip("/_")
    return slug


def hass_entity_ID_slugify(name):
    """ Slugify name to HASS Entity ID format """
    if name == '':
        return ''
    slug = unicode_slug.slugify(name, separator="_")
    return slug


def hass_system_name(slugify=False):
    """ Return a valid System name from Options setting (Default: OSPy) """
    name = options.name if len(options.name) else _('OSPy')
    if slugify:
        name = hass_entity_ID_slugify(name)
    return name


def validateJSON(jsonData):
    """Checking if the json format is correct"""
    try:
        json.loads(jsonData)
    except ValueError as err:
        return False
    return True

##################################################################################################################

def system_version():
    """ OSPy version and date """
    return ver_str + ' ' + ver_date


def system_UID():
    """ OSPy UUID based on the network adapter MAC address """
    return plugin_options['hass_uuid']


def system_web_url():
    """ URL to access OSPy web user interface.
    Redirection displayed in HASS devices user interface options """
    url = ospy_web_url()
    plugin_options['hass_ospy_fqdn'] = url
    return plugin_options['hass_ospy_fqdn']


def publish(topic, payload=''):
    """ MQTT publish helper function. Publish dictionary as JSON """
    client = _mqtt_client()
    if client:
        if isinstance(payload, dict):
            payload = json.dumps(payload, sort_keys=True)
        log.debug(NAME, datetime_string() + ' ' + _('Publish to topic') + ': {}, '.format(topic) + _('payload') + ': {}'.format(payload))
        safe_publish(client, topic, payload, qos=0, retain=True)


def removeTopic(topic):
    client = _mqtt_client()
    if client:
        safe_publish(client, topic, None, qos=0, retain=False)


class hass_device:
    def __init__(self):
        _deviceclass = None # sensor, binary-sensor, number....
        _devicetype = None  # temperature, humidity, duration, battery...
        _type = None
        _property = None
        _name = None
        _icon = None
        _unit = None
        _min = None
        _max = None
        _callback = None

    def createNumber(self, _devicetype, _type, _property, _name, _icon, _unit, _min, _max, _callback):
        self._deviceclass = "number"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = _unit
        self._min = _min
        self._max = _max
        self._callback = _callback
        return self

    def createSwitch(self, _devicetype, _type, _property, _name, _icon, _callback):
        self._deviceclass = "switch"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = None
        self._min = None
        self._max = None
        self._callback = _callback
        return self
    
    def createButton(self, _devicetype, _type, _property, _name, _icon, _callback):
        self._deviceclass = "button"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = None
        self._min = None
        self._max = None
        self._callback = _callback
        return self
    
    def createCategory(self, _devicetype, _type, _property, _name, _icon):
        self._deviceclass = "sensor"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = None
        self._min = None
        self._max = None
        self._callback = None
        return self
    
    def createBinarySensor(self, _devicetype, _type, _property, _name, _icon):
        self._deviceclass = "binary_sensor"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = None
        self._min = None
        self._max = None
        self._callback = None
        return self
    
    def createSensor(self, _devicetype, _type, _property, _name, _icon, _unit):
        self._deviceclass = "sensor"
        self._devicetype = _devicetype
        self._type = _type
        self._property = _property
        self._name = _name
        self._icon = _icon
        self._unit = _unit
        self._min = None
        self._max = None
        self._callback = None
        return self


def rain_delay_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    publish('{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property), payload)
    rain_blocks['hass'] = datetime.datetime.now() + datetime.timedelta(hours=float(int(payload)))
    stop_onrain()

def water_level_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    publish('{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property), payload)
    options.level_adjustment = int(payload) / 100

def scheduler_enable_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    publish('{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property), payload)
    options.scheduler_enabled = True if payload == "True" else False

def manual_mode_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    publish('{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property), payload)
    options.manual_mode = True if payload == "True" else False
    if payload == "True":
        publish('{}/{}/{}/availability'.format(plugin_options['mqtt_hass_topic'], "system", "scheduler_enabled"), "offline")
    else:
        publish('{}/{}/{}/availability'.format(plugin_options['mqtt_hass_topic'], "system", "scheduler_enabled"), "online")
    
def station_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    publish('{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property), payload)
    if payload == "True":
        start = datetime.datetime.now()
        mqn = _('Home Assistant')
        new_schedule = {
        'active': True,
        'program': -1,
        'station': device._id,
        'program_name': mqn,
        'fixed': True,
        'cut_off': 0,
        'manual': True,
        'blocked': False,
        'start': start,
        'original_start': start,
        'end': start + datetime.timedelta(days=3650),
        'uid': '%s-%s-%d' % (str(start), mqn, device._id),
        'usage': stations.get(device._id).usage
        }

        log.start_run(new_schedule)
        stations.activate(new_schedule['station'])
    else:
        stations.deactivate(device._id)
        active = log.active_runs()
        for interval in active:
            if interval['station'] == device._id:
                log.finish_run(interval)
    
program_runnow = signal('program_runnow')
def report_program_runnow():
    program_runnow.send()

def program_set(client, msg, device):
    payload = msg.payload.decode("utf-8", errors="replace")
    if payload == device._type:
        # first stop stations
        # log.finish_run(None)
        # stations.clear()
        # next run program id: xx
        # print(device._id)
        programs.run_now(int(device._id))
        balance_timer = Timer(0.1, programs.calculate_balances)
        balance_timer.daemon = True
        balance_timer.start()
        runtime.register_thread(balance_timer)
        report_program_runnow()
        time.sleep(0.2)
        stationsList = [] 
        for device in sender.devices:
            if device._type == "stations":
                stationsList.append(device)
        set_devices_default_values(stationsList)
        
    else:
        pass

def stop_all(client, msg, device):
    if not options.manual_mode:
        options.scheduler_enabled = False
        programs.run_now_program = None
        run_once.clear()
        log.finish_run(None)
        stations.clear()
        stationsList = []
        for device in sender.devices:
            if device._type == "stations":
                stationsList.append(device)
        set_devices_default_values(stationsList)


def normalize_ha_sensor_class_and_unit(device):
    device_class = device._devicetype
    unit = device._unit

    if device_class == "temperature":
        unit = "\u00b0C"
    elif device_class == "humidity" and unit != "%":
        device_class = None
    elif unit in ("m3", "m³") and "volume" in device._property:
        device_class = "volume"
        unit = "m³"

    return device_class, unit


def discovery_payload(device):
    """ Compose HASS discovery payload """
    payload = {}
    device_type, unit = normalize_ha_sensor_class_and_unit(device)
    
    if device._type == "stations":
        payload["device"] = {
        "identifiers": ["ospy_{}_s{}".format(system_UID(), device._id)],
        "manufacturer": "www.pihrt.com",
        "model": _('Station'),
        "name": device._name,
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        "via_device": "ospy_{}_{}".format(system_UID(), "station")
        }
    elif device._type == "sensor_THDS":
        payload["device"] = {
        "identifiers": ["ospy_{}_sensorTHDS{}".format(system_UID(), device._id)],
        "manufacturer": "www.pihrt.com",
        "model": _('THDS Sensor'),
        "name": device._name,
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        "via_device": "ospy_{}".format(system_UID())
        }
    elif device._type == "sensor_WTL":
        payload["device"] = {
        "identifiers": ["ospy_{}_sensor_WTL{}".format(system_UID(), device._id)],
        "manufacturer": "www.pihrt.com",
        "model": _('WTL Sensor'),
        "name": device._name,
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        "via_device": "ospy_{}".format(system_UID())
        }
    elif device._type == "programs":
        payload["device"] = {
        "identifiers": ["ospy_{}_p{}".format(system_UID(), device._id)],
        "manufacturer": "www.pihrt.com",
        "model": _('Program'),
        "name": device._name,
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        "via_device": "ospy_{}_{}".format(system_UID(), "program")
        }
    elif device._type == "program" or device._type == "station":
        payload["device"] = {
        "identifiers": ["ospy_{}_{}".format(system_UID(), device._type)],
        "manufacturer": "www.pihrt.com",
        "model": _('Component'),
        "name":  _('Programs') if device._type == "program"  else _('Stations') if device._type == "station" else _('Undefined'),
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        "via_device": "ospy_{}".format(system_UID())
        }
    else:
        payload["device"] = {
        "identifiers": ["ospy_{}".format(system_UID())],
        "manufacturer": "www.pihrt.com",
        "model": "OpenSprinkler Python",
        "name": hass_system_name(),
        "sw_version": system_version(),
        "serial_number": system_UID(),
        "configuration_url": system_web_url(),
        }

    payload["unique_id"] = 'ospy_{}{}{}_{}'.format(device._deviceclass, device._type, device._property, system_UID())
    if device_type is not None:
        payload["device_class"] = device_type
    payload["state_topic"] = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
    payload["availability_topic"] = '{}/{}/{}/availability'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
    
    if device._icon is not None:
        payload["icon"] = device._icon
    if unit is not None:
        payload["unit_of_measurement"] = unit
    if device._min is not None:
        payload["min"] = device._min
    if device._max is not None:
        payload["max"] = device._max
    if device._name is not None:
        payload["name"] = device._name
        if device._type == "stations":     # stations
            payload["name"] = ""
        if device._type == "sensor_THDS":  # air temp humi plugin (6xDS18b20 and DHT11 or DHT22)
            payload["name"] = ""
        if device._type == "sensor_WTL":   # tank monitor plugin (ultrasonic or current loop 4-20mA)
            payload["name"] = ""
        if device._type == "programs":     # programs
            payload["name"] = ""
    
    if device._deviceclass == "sensor":
        payload["value_template"] = "{{ value_json.state }}"
    elif device._deviceclass == "binary_sensor":
        payload["value_template"] = "{{ value_json.state }}"
        payload["payload_off"] = "False"
        payload["payload_on"] = "True"
    elif device._deviceclass == "number":
        if device._callback is not None:
            payload["value_template"] = "{{ value_json.number }}"
            payload["command_topic"] = '{}/{}/{}/set'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
            subscribe(payload["command_topic"], device._callback, device)
        else:
            raise ValueError(_('Callback cannot be Null for device_class = number'))
    elif device._deviceclass == "switch":
        if device._callback is not None:
            payload["command_topic"] = '{}/{}/{}/set'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
            payload["payload_off"] = "False"
            payload["payload_on"] = "True"
            subscribe(payload["command_topic"], device._callback, device)
        else:
            raise ValueError(_('Callback cannot be Null for device_class = switch'))
    elif device._deviceclass == "button":
        if device._callback is not None:
            payload["value_template"] = "{{ value_json.state }}"
            payload["command_topic"] = '{}/{}/{}/set'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
            payload["payload_press"] = device._type
            subscribe(payload["command_topic"], device._callback, device)
        else:
            raise ValueError(_('Callback cannot be Null for device_class = button'))
        

    return payload

def discovery_topic_get(component, name):
    """Return HASS Discovery topic for the entity"""
    return ('{}/{}/{}/{}/config'.format(plugin_options['mqtt_hass_discovery_topic_prefix'], component, system_UID(), name))

def compare_hass_devices(device1, device2):
    return (
        device1._deviceclass == device2._deviceclass and
        device1._devicetype == device2._devicetype and
        device1._type == device2._type and
        device1._property == device2._property)
    
def find_missing_elements(array1, array2):
    missing_devices = []
    try:
        for device2 in array2:
            found = False
            for device1 in array1:
                if compare_hass_devices(device1, device2):
                    found = True
                    break
            if not found:
                missing_devices.append(device2)
    except:
        log.error(NAME, _('Cannot find missing elements.'))
        pass

    return missing_devices

def topic_state(device):
    return '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)

def create_temp_sensor(property_name, name, sensor_id):
    sensor = hass_device().createSensor("temperature", "sensor_THDS", property_name, name, None, "\u00b0C")
    sensor._isDS = False
    sensor._isDHT = False
    sensor._isOK = True
    sensor._id = sensor_id
    return sensor

def air_temp_active_ds_indexes(air_temp_humi):
    try:
        return air_temp_humi.DS18B20_active_indexes()
    except AttributeError:
        pass

    indexes = []
    if air_temp_humi.plugin_options['ds_enabled']:
        for ds in range(0, min(int(air_temp_humi.plugin_options['ds_used']), 6)):
            try:
                if air_temp_humi.plugin_options['ds%d_enabled' % ds]:
                    indexes.append(ds)
            except KeyError:
                indexes.append(ds)
    return indexes

def air_temp_ds_is_enabled(air_temp_humi, index):
    try:
        return air_temp_humi.DS18B20_is_enabled(index)
    except AttributeError:
        return index in air_temp_active_ds_indexes(air_temp_humi)

def air_temp_ds_value(air_temp_humi, index):
    try:
        return air_temp_humi.DS18B20_read_probe(index)
    except AttributeError:
        if air_temp_humi.sender is not None:
            return air_temp_humi.sender.status.get('DS{}'.format(index), -127)
    return -127

def air_temp_ds_is_error(value):
    try:
        return float(value) == -127
    except (TypeError, ValueError):
        return True

def air_temp_dht_value(air_temp_humi, key):
    if key == 'temp':
        try:
            return air_temp_humi.DHT_read_temp_value()
        except AttributeError:
            pass
    if key == 'humi':
        try:
            return air_temp_humi.DHT_read_humi_value()
        except AttributeError:
            pass
    if air_temp_humi.sender is not None:
        return air_temp_humi.sender.status.get(key)
    return None

def current_loop_tank_enabled(tank_options, index):
    return bool(tank_options['en_tank{}'.format(index + 1)])

def create_water_tank_sensor(property_name, name, sensor_id, unit):
    device_type = "volume" if "volume" in property_name else None
    sensor = hass_device().createSensor(device_type, "sensor_WTL", property_name, name, "mdi:waves-arrow-up", unit)
    sensor._id = sensor_id
    sensor._is_sonic = False
    sensor._is_current_loop = False
    sensor._tank_index = None
    return sensor

def discovery_publish():
    """Publish MQTT HASS Discovery config to HASS"""

    # https://www.home-assistant.io/integrations/mqtt/#configuration-via-mqtt-discovery sekce Configuration of MQTT components via MQTT discovery
    
    baseDevices = []
    sensorTHDSDevices = []
    sensorWTLDevices = []

    baseDevices.append(hass_device().createNumber("duration", "system", "rain_delay",  _('Rain delay'), "mdi:timer-cog-outline", "h", 0, 100, rain_delay_set)) #TODO add max value based on settings
    baseDevices.append(hass_device().createNumber(None, "system", "water_level",  _('Water level'), "mdi:car-coolant-level", "%", 0, 500, water_level_set))
    baseDevices.append(hass_device().createSwitch("switch", "system", "scheduler_enabled",  _('Scheduler'), "mdi:calendar", scheduler_enable_set))
    baseDevices.append(hass_device().createSwitch("switch", "system", "manual_mode",  _('Manual operation'), None, manual_mode_set))
    baseDevices.append(hass_device().createBinarySensor("moisture", "system", "rain_sensed",  _('Rain sensor'), None))

    #create subcategories
    baseDevices.append(hass_device().createButton(None, "station", "station",  _("Stop All Stations"), "mdi:sprinkler-variant", stop_all))
    baseDevices.append(hass_device().createButton(None, "program", "program",  _("Stop All Stations"), "mdi:timer-play-outline", stop_all))
    
    
    for i in range(0, options.output_count): # create stations
        device = hass_device().createSwitch(None, "stations", "station_{}".format(i),  stations.get(int(i)).name if plugin_options['hass_device_is_station_name'] else _("Station") + " {0:02d}".format(i + 1), "mdi:sprinkler-variant", station_set)
        device._id = i
        if stations.get(int(device._id)).enabled:
            baseDevices.append(device)
        else:
            remove_device(device)

    for program in programs.get():           # create programs
        device = hass_device().createButton(None, "programs", "program_{}".format(program.index),  _('Run') + ": {0:02d}".format(program.index + 1) + " " + program.name, "mdi:timer-play-outline", program_set)
        device._id = program.index
        baseDevices.append(device)

    try:
        if plugin_options['ext_water_sonic']:
            if not plugin_is_running('tank_monitor'):
                raise ImportError
            from plugins import tank_monitor
            if (tank_monitor.tank_options['use_sonic']):
                sensor_water_tank_percent = hass_device().createSensor("humidity", "sensor_WTL", "tank_percent", _('Tank level'), "mdi:waves-arrow-up", "%")
                sensor_water_tank_volume = hass_device().createSensor("volume", "sensor_WTL", "tank_volume", _('Tank volume'), "mdi:waves-arrow-up", "m³")
                sensor_water_tank_percent._id = 400 # mqtt unique ID placeholder, 400 for water level percent, 401 for volume
                sensor_water_tank_volume._id = 401
                sensor_water_tank_percent._is_sonic = True
                sensor_water_tank_volume._is_sonic = True
                sensor_water_tank_percent._is_current_loop = False
                sensor_water_tank_volume._is_current_loop = False
                sensor_water_tank_percent._tank_index = None
                sensor_water_tank_volume._tank_index = None
                sensorWTLDevices.append(sensor_water_tank_percent)
                sensorWTLDevices.append(sensor_water_tank_volume)
                body = '<br><b>' + _('Tank monitor') + '</b><ul>'
                logtext = _('Tank monitor') + '-> \n'
                percent = tank_monitor.get_all_values()[1]
                volume = tank_monitor.get_all_values()[3]
                #cm = tank_monitor.get_all_values()[0]
                #ping = tank_monitor.get_all_values()[2]
                #units = tank_monitor.get_all_values()[4] 
                body += '<li>' + _('Percent {}%').format(percent) + '\n</li>'
                body += '<li>' + _('Volume {}m3').format(volume) + '\n</li>'  
                logtext += _('Percent {}%, volume {}m3').format(percent, volume)
                body += '</ul>'   
                log.info(NAME, logtext)
            else:
                sensor_water_tank_percent = hass_device().createSensor("moisture", "sensor_WTL", "tank_percent", _('Tank level'), "mdi:waves-arrow-up", "%")
                sensor_water_tank_volume = hass_device().createSensor("volume", "sensor_WTL", "tank_volume", _('Tank volume'), "mdi:waves-arrow-up", "m³")
                remove_device(sensor_water_tank_percent)
                remove_device(sensor_water_tank_volume)
            
    except Exception:
        log.debug(NAME, _('Cannot import plugin: tank_monitor.'))
        pass

    try:
        if not plugin_is_running('air_temp_humi'):
            raise ImportError
        from plugins import air_temp_humi
        #TODO remove from discovery topic when removed - create remove function. HASS dahsboard removes entity after refresh.
        if air_temp_humi.plugin_options['enabled']: #plugin enabled
            if air_temp_humi.plugin_options['enable_dht']: ##DHT enabled, add to discovery
                if plugin_options['ext_dht']:
                    dhtName = air_temp_humi.plugin_options['label']
                    sensorH = hass_device().createSensor( "humidity", "sensor_THDS", "HDT_humidity", dhtName + " " +  _('Humidity'), None, "%")
                    sensorH._isDHT = True
                    sensorH._isDS = False 
                    sensorH._id = 500 #mqtt unique ID placeholder, 500 for humidity, 501 for temperature
                    sensorT = hass_device().createSensor( "temperature", "sensor_THDS", "HDT_temperature", dhtName + " " + _('Temperature'), None, "\u00b0C")
                    sensorT._isDHT = True
                    sensorT._isDS = False
                    sensorT._id = 501
                    sensorTHDSDevices.append(sensorH)
                    sensorTHDSDevices.append(sensorT)
            
            if plugin_options['ext_ds1-6']:
                for ds in air_temp_active_ds_indexes(air_temp_humi):
                    sensor = create_temp_sensor("DS_temperature{}".format(ds), air_temp_humi.plugin_options['label_ds%d' % ds] + " " + _('Temperature'), ds)
                    sensor._isDS = True
                    sensor._isDHT = False
                    sensor._isOK = air_temp_ds_value(air_temp_humi, ds) != -127
                    sensorTHDSDevices.append(sensor)

            if False and air_temp_humi.plugin_options['ds_enabled'] and air_temp_humi.plugin_options['ds_used'] > 0:
                if plugin_options['ext_ds1-6']:
                    for ds in range(0, air_temp_humi.plugin_options['ds_used']):
                        sensor = hass_device().createSensor( "temperature", "sensor_THDS", "DS_temperature{}".format(ds), air_temp_humi.plugin_options['label_ds%d' % ds] + " " + _('Temperature'), None, "â„")
                        sensor._isDS = True
                        sensor._isDHT = False
                        sensor._id = ds
                        sensorTHDSDevices.append(sensor)
                        
            if plugin_options['ext_ds1-6']:
                body = '<br><b>' + _('Temperature DS1-DS6') + '</b><ul>'
                logtext = _('Temperature DS1-DS6') + '-> \n'
                values = []
                for i in air_temp_active_ds_indexes(air_temp_humi):
                    value = air_temp_ds_value(air_temp_humi, i)
                    values.append(value)
                    body += '<li>' + '%s' % air_temp_humi.plugin_options['label_ds%d' % i] + ': ' + '%.1f \u2103' % value + '\n</li>'
                    logtext += '%s' % air_temp_humi.plugin_options['label_ds%d' % i] + ': ' + '%.1f \u2103\n' % value
                body += '</ul>'   
                if values and not all(air_temp_ds_is_error(value) for value in values):
                    log.info(NAME, logtext)

    except Exception:
        log.debug(NAME, _('Cannot import plugin: air temp humi.'))
        pass

    try:
        if plugin_options['ext_water_current']:
            if not plugin_is_running('current_loop_tanks_monitor'):
                raise ImportError
            from plugins import current_loop_tanks_monitor
            tank_options = current_loop_tanks_monitor.plugin_options
            logtext = _('Current loop tanks monitor') + '-> \n'
            for i in range(0, 4):
                if not current_loop_tank_enabled(tank_options, i):
                    continue
                label = current_loop_tanks_monitor.tanks['label'][i]
                percent = current_loop_tanks_monitor.tanks['levelPercent'][i]
                volume = current_loop_tanks_monitor.tanks['volumeLiter'][i]
                sensor_water_tank_percent = create_water_tank_sensor("current_tank{}_percent".format(i + 1), '{} {}'.format(label, _('Tank level')), 410 + (i * 2), "%")
                sensor_water_tank_volume = create_water_tank_sensor("current_tank{}_volume".format(i + 1), '{} {}'.format(label, _('Tank volume')), 411 + (i * 2), "m3")
                sensor_water_tank_percent._is_current_loop = True
                sensor_water_tank_volume._is_current_loop = True
                sensor_water_tank_percent._tank_index = i
                sensor_water_tank_volume._tank_index = i
                sensorWTLDevices.append(sensor_water_tank_percent)
                sensorWTLDevices.append(sensor_water_tank_volume)
                logtext += _('{} {:.2f} %, {:.2f} m3').format(label, percent, volume/1000) + '\n'
            if logtext != _('Current loop tanks monitor') + '-> \n':
                log.info(NAME, logtext)

            i = 0 # legacy single-tank publishing block kept disabled
            if False and tank_options['en_tank{}'.format(i+1)]:
                label = current_loop_tanks_monitor.tanks['label'][i]
                percent = current_loop_tanks_monitor.tanks['levelPercent'][i]
                volume = current_loop_tanks_monitor.tanks['volumeLiter'][i]
                #level_cm = current_loop_tanks_monitor.tanks['levelCm'][i]
                #volt = current_loop_tanks_monitor.tanks['voltage'][i]
                sensor_water_tank_percent = hass_device().createSensor("humidity", "sensor_WTL", "tank_percent", '{} '.format(label), "mdi:waves-arrow-up", "%")
                sensor_water_tank_volume = hass_device().createSensor("humidity", "sensor_WTL", "tank_volume", '{} '.format(label), "mdi:waves-arrow-up", "m³")
                sensor_water_tank_percent._id = 410 # mqtt unique ID placeholder, 410 for water level percent, 411 for volume
                sensor_water_tank_volume._id = 411
                sensorWTLDevices.append(sensor_water_tank_percent)
                sensorWTLDevices.append(sensor_water_tank_volume)
                body = '<br><b>' + _('Tank monitor') + '</b><ul>'
                logtext = _('Tank monitor') + '-> \n'    
                body += '<li>' + ('{}').format(label) + '\n</li>'
                body += '<li>' + '{:.2f} %'.format(percent) + '\n</li>'
                body += '<li>' + '{:.2f} m3'.format(volume/1000) + '\n</li>'  
                logtext += _('{} {:.2f} %, {:.2f} m3').format(label, percent, volume/1000)
                body += '</ul>'   
                log.info(NAME, logtext)
            if False:
                sensor_water_tank_percent = hass_device().createSensor("moisture", "sensor_WTL", "tank_percent", '{} '.format(label), "mdi:waves-arrow-up", "%")
                sensor_water_tank_volume = hass_device().createSensor("volume", "sensor_WTL", "tank_volume",'{} '.format(label), "mdi:waves-arrow-up", "m³")
                remove_device(sensor_water_tank_percent)
                remove_device(sensor_water_tank_volume)
            
    except Exception:
        log.debug(NAME, _('Cannot import plugin: current_loop_tanks_monitor.'))
        pass 

    for component in baseDevices:
        payload = discovery_payload(component)
        topic = discovery_topic_get(component._deviceclass, component._property)
        if topic and payload:
            publish(topic, payload)
        set_devices_online(component)
        
    for sensor in sensorTHDSDevices:
        payload = discovery_payload(sensor)
        topic = discovery_topic_get(sensor._deviceclass, sensor._property)
        if topic and payload:
            publish(topic, payload)
        set_devices_online(sensor)
    
    if sender.sensors_temp_humi_ds is not None:
        missingDevices = find_missing_elements(sensorTHDSDevices, sender.sensors_temp_humi_ds)
        for device in missingDevices:
            remove_device(device)
            
    if sender.devices is not None:
        missingDevices = find_missing_elements(baseDevices, sender.devices)
        for device in missingDevices:
            remove_device(device)

    for sensor in sensorWTLDevices:
        payload = discovery_payload(sensor)
        topic = discovery_topic_get(sensor._deviceclass, sensor._property)
        if topic and payload:
            publish(topic, payload)
        set_devices_online(sensor)
  
    sender.devices = baseDevices
    sender.sensors_temp_humi_ds = sensorTHDSDevices
    sender.sensors_tanks = sensorWTLDevices
    
    set_devices_default_values(baseDevices)

    update_temp_humi_ds(sensorTHDSDevices)
    update_tank_level(sensorWTLDevices)
    
    set_devices_signal()
    with _health_lock:
        _health_state['last_discovery'] = time.time()


def set_devices_online(device): # set inital values to HASS after plugin start
    try:
        topic = '{}/{}/{}/availability'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
        if device._property == "scheduler_enabled" and options.manual_mode:
            publish(topic, "offline")
        elif device._property == "rain_sensed" and not options.rain_sensor_enabled:
            publish(topic, "offline")
        elif device._type == "stations" and not stations.get(int(device._id)).enabled:
            publish(topic, "offline")
        elif device._type == "sensor_THDS":
            if getattr(device, '_isOK', True):
                publish(topic, "online")
            else:
                publish(topic, "offline")
        elif device._type == "sensor_WTL":
            if getattr(device, '_isOK', True):
                publish(topic, "online")
            else:
                publish(topic, "offline")
        elif device._type == "programs":
            publish(topic, "online")
        else:
            publish(topic, "online")
    except Exception as e:
        log.error(NAME, _('Cannot set devices online.') + '{}'.format(e))
        pass

def remove_device(device):
    try:
        topic = discovery_topic_get(device._deviceclass, device._property)
        removeTopic(topic)
    except:
        log.error(NAME, _('Cannot remove device.'))
        pass

def set_devices_default_values(devices):
    
    for device in devices:
        try:
            payload = {}
            topic = {}
            if device._property == "rain_delay":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload["number"] = int(int(round(rain_blocks.seconds_left())) / 3600)
            elif device._property == "water_level":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload["number"] = int(options.level_adjustment * 100)
            elif device._property == "scheduler_enabled":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload["state"] = str(options.scheduler_enabled)
            elif device._property == "manual_mode":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload["state"] = str(options.manual_mode)
            elif device._property == "rain_sensed":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload["state"] = str(inputs.rain_sensed())
            elif device._type == "stations":
                topic = '{}/{}/{}/state'.format(plugin_options['mqtt_hass_topic'], device._type, device._property)
                payload = str(stations.get(device._id).active)
            else:
                log.debug(NAME, _('Not visible device propertly was found') + ': {}'.format(device._property))
#TODO pryc                
                print(device._property)

            if topic and payload:
                publish(topic, payload)
        except:
            log.error(NAME, _('Cannot set devices default values.'))
            log.debug(NAME, _('Error') + ':\n' + traceback.format_exc())
            pass

def update_device_values(name, **kw):
    if sender is None or sender.devices is None:
        return
    try:
        for device in sender.devices:
            set_devices_online(device)
        set_devices_default_values(sender.devices)
    except:
        log.error(NAME, _('Cannot update data from plugins.'))
        pass

def update_temp_humi_ds(sensors):
    for device in sensors:
        if device._type == "sensor_THDS":
            try:
                if not plugin_is_running('air_temp_humi'):
                    device._isOK = False
                    set_devices_online(device)
                    continue

                from plugins import air_temp_humi
                 
                payload = {}
                topic = {}
                if device._isDHT is not None and device._isDHT and plugin_options['ext_dht']:
                    if device._property == "HDT_humidity":
                        topic = topic_state(device)
                        payload["state"] = air_temp_dht_value(air_temp_humi, 'humi')
                    if device._property == "HDT_temperature":
                        topic = topic_state(device)
                        payload["state"] = air_temp_dht_value(air_temp_humi, 'temp')
                    device._isOK = payload.get("state") is not None
                    set_devices_online(device)
                if device._isDS is not None and device._isDS and plugin_options['ext_ds1-6']:
                    topic = topic_state(device)
                    if air_temp_ds_is_enabled(air_temp_humi, device._id):
                        payload["state"] = air_temp_ds_value(air_temp_humi, device._id)
                    else:
                        payload["state"] = -127
                    device._isOK = False if payload["state"] == -127 else True
                    set_devices_online(device)
                    try:
                        send_ds_value = plugin_options['ext_ds_errors'] or float(payload["state"]) >= -100
                    except (TypeError, ValueError):
                        send_ds_value = True
                    if not send_ds_value:
                        continue
                if topic and payload and payload.get("state") is not None:
                    publish(topic, payload)
            except Exception:
                device._isOK = False
                set_devices_online(device)
                log.error(NAME, _('Cannot import plugin: air temp humi.'))
                log.debug(NAME, _('Error') + ':\n' + traceback.format_exc())

def update_tank_level(sensors):
    for device in sensors:
        if device._type == "sensor_WTL":
            if plugin_options['ext_water_sonic'] and getattr(device, '_is_sonic', False):
                try:
                    if not plugin_is_running('tank_monitor'):
                        device._isOK = False
                        set_devices_online(device)
                        continue

                    from plugins import tank_monitor
                 
                    payload = {}
                    topic = {}
                    if device._property == "tank_percent":
                        percent = tank_monitor.get_all_values()[1]
                        topic = topic_state(device)
                        payload["state"] = percent
                        set_devices_online(device)
                        if topic and payload:
                            publish(topic, payload)
                    if device._property == "tank_volume":
                        volume = tank_monitor.get_all_values()[3]
                        topic = topic_state(device)
                        payload["state"] = volume
                        set_devices_online(device)
                        if topic and payload:
                            publish(topic, payload)
                except Exception:
                    device._isOK = False
                    set_devices_online(device)
                    log.error(NAME, _('Cannot import plugin: tank_monitor.'))
                    log.debug(NAME, _('Error') + ':\n' + traceback.format_exc())

            if plugin_options['ext_water_current'] and getattr(device, '_is_current_loop', False):
                try:
                    if not plugin_is_running('current_loop_tanks_monitor'):
                        device._isOK = False
                        set_devices_online(device)
                        continue

                    from plugins import current_loop_tanks_monitor
                 
                    payload = {}
                    topic = {}
                    i = device._tank_index
                    if i is None or not current_loop_tank_enabled(current_loop_tanks_monitor.plugin_options, i):
                        device._isOK = False
                        set_devices_online(device)
                        continue
                    if device._property == "current_tank{}_percent".format(i + 1):
                        percent = current_loop_tanks_monitor.tanks['levelPercent'][i]
                        topic = topic_state(device)
                        payload["state"] = '{:.2f}'.format(percent)
                        set_devices_online(device)
                        if topic and payload:
                            publish(topic, payload)
                    if device._property == "current_tank{}_volume".format(i + 1):
                        volume = current_loop_tanks_monitor.tanks['volumeLiter'][i]
                        topic = topic_state(device)
                        payload["state"] = '{:.2f}'.format(volume/1000) 
                        set_devices_online(device)
                        if topic and payload:
                            publish(topic, payload)
                except Exception:
                    device._isOK = False
                    set_devices_online(device)
                    log.error(NAME, _('Cannot import plugin: current_loop_tanks_monitor.'))
                    log.debug(NAME, _('Error') + ':\n' + traceback.format_exc())

def update_device_plugin_settings(name, **kw):
    discovery_publish()
    
def remove_hass_ospy():
    if sender is None or sender.devices is None:
        return
    for device in sender.devices:
        remove_device(device)
        

def set_devices_signal():
    global _signal_receivers
    disconnect_device_signals()
    value_events = (
        'loggedin', 'value_change', 'option_change', 'rebooted', 'restarted',
        'station_names', 'program_toggled', 'program_runnow', 'zone_change',
        'rain_active', 'rain_not_active', 'master_one_on', 'master_one_off',
        'master_two_on', 'master_two_off', 'pressurizer_master_relay_on',
        'pressurizer_master_relay_off', 'poweroff', 'ospyupdate', 'station_on',
        'station_off', 'station_clear', 'internet_available',
        'internet_not_available', 'rain_delay_set', 'rain_delay_remove',
    )
    discovery_events = (
        'program_change', 'program_deleted', 'hass_plugin_update',
        'air_temp_humi_plugin_update',
    )
    _signal_receivers = [
        (signal(event_name), update_device_values)
        for event_name in value_events
    ] + [
        (signal(event_name), update_device_plugin_settings)
        for event_name in discovery_events
    ]
    for event_signal, receiver in _signal_receivers:
        event_signal.connect(receiver)


def disconnect_device_signals():
    global _signal_receivers
    for event_signal, receiver in _signal_receivers:
        event_signal.disconnect(receiver)
    _signal_receivers = []
    


################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """ Load an html page for entering adjustments. """

    def GET(self):
        global slugify_is_installed
        global mqtt_is_installed
        msg = ''
        if not slugify_is_installed:
            msg = _('Error: slugify not installed. Install it to system. sudo apt install python3-slugify.')
        elif not mqtt_is_installed:
            msg += ' ' + _('Error: paho-mqtt is not installed. Install it to system. sudo apt install python3-paho-mqtt.')
        else:
            msg = ''
        return self.plugin_render.mqtt_home_assistant(plugin_options, log.events(NAME), msg, is_connected())

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        plugin_options.web_update(qdict)
        updateSignal = signal('hass_plugin_update')
        updateSignal.send()
        raise web.seeother(plugin_url(settings_page), True)


class help_page(ProtectedPage):
    """ Load an html page for help """

    def GET(self):
        return self.plugin_render.mqtt_home_assistant_help()


class settings_json(ProtectedPage):
    """ Returns plugin settings in JSON format """

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            settings = dict(plugin_options)
            if settings.get('mqtt_user_password'):
                settings['mqtt_user_password'] = '********'
            return json.dumps(settings)
        except:
            return {}

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(_health_state, ('started', 'last_connected', 'last_disconnected', 'last_publish', 'last_discovery', 'last_error'), _health_lock)
    return snapshot('mqtt_home_assistant', enabled=True, running=alive(sender), state=state,
                    data={'connected': _is_connected}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Cached Home Assistant MQTT connection and discovery/publish timestamps; no credentials.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
