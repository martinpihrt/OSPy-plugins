# -*- coding: utf-8 -*-

__author__ = 'Martin Pihrt'
# This plugin sends data to I2C for LCD 16x2 char with PCF8574.
# Visit for more: https://pihrt.com/clanky/arduino-uno-deska-i2c-lcd-16x2.
# This plugin requires python pylcd.py library


import json
import time
import traceback
from datetime import datetime

from threading import Thread, Lock

import web
from ospy import helpers
from ospy import version
from ospy.inputs import inputs
from ospy.options import options
from ospy.log import log
from plugins import PluginOptions, plugin_url, get_runtime
from ospy.webpages import ProtectedPage
from ospy.helpers import ASCI_convert, datetime_string, verify_csrf
from ospy.i2c_guard import i2c_transaction
from ospy.stations import stations
from ospy.sensors import sensors

from blinker import signal

global blocker, blocker_until, L1web, L2web, last_i2c_busy_log
blocker = False
blocker_until = 0
L1web = ''
L2web = ''
last_i2c_busy_log = 0
runtime = get_runtime()
_health_lock = Lock()
_health_state = {
    'started': 0,
    'last_success': 0,
    'last_error': 0,
    'last_error_message': '',
    'last_error_busy': False,
    'last_address_found': 0,
}

NAME = 'LCD Display'
MENU =  _('Package: LCD Display')
LINK = 'settings_page'

lcd_options = PluginOptions(
    NAME,
    {
        "use_lcd": True,
        "debug_line": True,
        "address": 0,
        "d_system_name": True,
        "d_sw_version_date": True,
        "d_ip": True,
        "d_port": True,
        "d_cpu_temp": True,
        "d_time_date": True,
        "d_uptime": True,
        "d_rain_sensor": True,
        "d_last_run": True,
        "d_pressure_sensor": True,
        "d_water_tank_level": True,
        "d_running_stations": True,
        "d_temperature": True,
        "d_sched_manu": True,
        "d_syst_enabl": True,
        "d_sensors": True,
        "hw_PCF8574": 1,              # 0-4, default is 1 LCD1602 china I2C display
        "d_current_tanks": True,
        "d_wind_speed": True,
        "d_notify": True,
    }
)


################################################################################
# Main function loop:                                                          #
################################################################################
class LCDSender(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self._stop_event = runtime.stop_event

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
        global blocker, blocker_until
        report_index = 0
        
        rebooted = signal('rebooted')
        rebooted.connect(notify_rebooted)

        restarted = signal('restarted')
        restarted.connect(notify_restarted)
        
        poweroff = signal('poweroff')
        poweroff.connect(notify_poweroff)

        ospyupdate = signal('ospyupdate')
        ospyupdate.connect(notify_ospyupdate)
        
        while not self._stop_event.is_set():
            try:
                if blocker:
                    if blocker_until and time.time() >= blocker_until:
                        blocker = False
                        blocker_until = 0
                    else:
                        self._sleep(1)
                        continue

                if lcd_options['use_lcd']  and not blocker:  # if LCD plugin is enabled
                    if lcd_options['debug_line']:
                        log.clear(NAME)

                    if report_index == 0:
                        reinit_lcd()

                    line1 = get_report(report_index)
                    line2 = get_report(report_index + 1)
                    
                    skip_lines = False
                    if line1 is None and line2 is None:
                        skip_lines = True

                    if not skip_lines:    
                        update_lcd(line1, line2)
                        if lcd_options['debug_line'] and line1 is not None:
                            L1 = line1.decode('utf8')
                            log.info(NAME, L1)
                        if lcd_options['debug_line'] and line2 is not None:
                            L2 = line2.decode('utf8') 
                            log.info(NAME, L2)
                        self._sleep(2)

                    report_index += 2
                    if report_index > LCD_LAST_REPORT_INDEX - 1:
                        report_index = 0

                    time.sleep(0.1)

            except Exception as e:
                if is_i2c_busy_error(e):
                    record_lcd_error(_('I2C bus is busy.'), busy=True)
                    log_i2c_busy()
                else:
                    record_lcd_error(str(e))
                    log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())
                self._sleep(5)


lcd_sender = None


class DummyLCD(object):
    def __init__(self):
        self._lines = (' ' * 17) + '/' + (' ' * 17)

    lcd_clear = __init__

    def lcd_puts(self, text, line):
        if isinstance(text, bytes):
            text = text.decode('utf8', 'replace')
        text = text[:16]
        if line == 1:
            self._lines = '{}'.format(text) + self._lines[len(text):]
        elif line == 2:
            self._lines = self._lines[:20] + '{}'.format(text) + self._lines[20 + len(text):]

dummy_lcd = DummyLCD()
cached_lcd = None
cached_lcd_key = None
last_lcd_lines = None
LCD_WIDTH = 16
LCD_DDRAM_LINE_WIDTH = 40
LCD_SCROLL_DELAY = 0.25
LCD_LAST_REPORT_INDEX = 35

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global lcd_sender
    if lcd_sender is None:
        with _health_lock:
            _health_state['started'] = time.time()
            _health_state['last_error_message'] = ''
            _health_state['last_error_busy'] = False
        lcd_sender = LCDSender()
        runtime.register_thread(lcd_sender)


def stop():
    global lcd_sender
    if lcd_sender is not None:
        lcd_sender.stop()
        lcd_sender.join(5)
        lcd_sender = None
    signal('rebooted').disconnect(notify_rebooted)
    signal('restarted').disconnect(notify_restarted)
    signal('poweroff').disconnect(notify_poweroff)
    signal('ospyupdate').disconnect(notify_ospyupdate)
    reset_lcd_cache()


def reset_lcd_cache():
    global cached_lcd, cached_lcd_key, last_lcd_lines
    cached_lcd = None
    cached_lcd_key = None
    last_lcd_lines = None


def record_lcd_success():
    with _health_lock:
        _health_state['last_success'] = time.time()
        _health_state['last_error_message'] = ''
        _health_state['last_error_busy'] = False


def record_lcd_error(message, busy=False):
    with _health_lock:
        _health_state['last_error'] = time.time()
        _health_state['last_error_message'] = str(message).splitlines()[-1]
        _health_state['last_error_busy'] = bool(busy)


def block_lcd_updates(seconds=15):
    global blocker, blocker_until
    blocker = True
    blocker_until = time.time() + seconds


def reinit_lcd():
    """Re-send LCD init without changing the stored I2C address."""
    global cached_lcd, cached_lcd_key, last_lcd_lines
    cached_lcd = None
    cached_lcd_key = None
    last_lcd_lines = None
    return get_lcd()


def get_lcd():
    global cached_lcd, cached_lcd_key

    if lcd_options['address'] == 0:
        find_lcd_address()

    key = (lcd_options['address'], helpers.get_rpi_revision(), lcd_options['hw_PCF8574'])
    if cached_lcd is not None and cached_lcd_key == key:
        return cached_lcd

    if lcd_options['address'] != 0:
        from . import pylcd  # Library for LCD 16x2 PCF8574

        cached_lcd = pylcd.lcd(lcd_options['address'], 0 if helpers.get_rpi_revision() == 1 else 1, lcd_options['hw_PCF8574']) # (address, bus, hw version for expander)
        # DF - alter RPi version test fallback to value that works on BBB
    else:
        cached_lcd = dummy_lcd

    cached_lcd_key = key
    return cached_lcd


def lcd_bytes(line):
    if line is None:
        return b''
    if isinstance(line, bytes):
        return line
    return ASCI_convert(str(line))


def lcd_window(line, position):
    if len(line) <= LCD_WIDTH:
        return line.ljust(LCD_WIDTH, b' ')
    return line[position:position + LCD_WIDTH].ljust(LCD_WIDTH, b' ')


def write_lcd_lines(lcd, line1, line2):
    global last_lcd_lines

    lines = (line1, line2)
    if lines == last_lcd_lines:
        return

    if last_lcd_lines is None or line1 != last_lcd_lines[0]:
        try_io(lambda: lcd.lcd_puts(line1, 1))
    if last_lcd_lines is None or line2 != last_lcd_lines[1]:
        try_io(lambda: lcd.lcd_puts(line2, 2))
    last_lcd_lines = lines


def is_i2c_busy_error(error):
    if not isinstance(error, (IOError, OSError)):
        return False

    return 'I2C bus is busy' in str(error)


def log_i2c_busy():
    global last_i2c_busy_log

    now = time.time()
    if now - last_i2c_busy_log < 60:
        return

    last_i2c_busy_log = now
    log.warning(NAME, _('I2C bus is busy; LCD update skipped and will retry.'))


def write_lcd_buffer(lcd, line1, line2):
    write_lcd_lines(
        lcd,
        line1[:LCD_DDRAM_LINE_WIDTH].ljust(LCD_DDRAM_LINE_WIDTH, b' '),
        line2[:LCD_DDRAM_LINE_WIDTH].ljust(LCD_DDRAM_LINE_WIDTH, b' ')
    )


def can_use_hardware_scroll(lcd, line1, line2):
    return (
        hasattr(lcd, 'lcd_home') and
        hasattr(lcd, 'lcd_shift_left') and
        max(len(line1), len(line2)) <= LCD_DDRAM_LINE_WIDTH
    )


def hardware_scroll_lcd(lcd, line1, line2, max_position):
    try_io(lambda: lcd.lcd_home())
    write_lcd_buffer(lcd, line1, line2)
    for position in range(max_position):
        time.sleep(LCD_SCROLL_DELAY)
        try_io(lambda: lcd.lcd_shift_left())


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


def get_active_state():
    station_state = False
    station_result = ''
    for station in stations.get(): # check if station runing
      if station.active:
        station_state = True       # yes runing
        station_result += '{}'.format(station.index+1) + _(',') + ' ' # station number runing ex: 2, 6, 20,
    if station_state:
      return station_result
    else:
      return False

def maping(OldValue, OldMin, OldMax, NewMin, NewMax):
    ### Convert a number range to another range ###
    OldRange = OldMax - OldMin
    NewRange = NewMax - NewMin
    if OldRange == 0:
        NewValue = NewMin
    else:
        NewRange = NewMax - NewMin
        NewValue = (((OldValue - OldMin) * NewRange) / OldRange) + NewMin
    return NewValue

def get_tank_cm(level, dbot, dtop):
    ### Return level from top and bottom distance ###
    try:
        if level < 0:
            return -1
        tank = maping(level, int(dbot), int(dtop), 0, (int(dbot)-int(dtop)))
        if tank >= 0:
            return tank
        else:
            return -1
    except:
        return -1

def get_percent(level, dbot, dtop):
    ### Return level 0-100% from top and bottom distance ###
    try:
        if level >= 0:
            perc = float(level)/float((int(dbot)-int(dtop)))
            perc = float(perc)*100.0 
            if perc > 100.0:
                perc = 100.0
            if perc < 0.0:
                perc = -1.0
            return int(perc)
        else:
            return -1
    except:
        return -1

def get_report(index):
    result = None

    if index == 0:
        if lcd_options['d_system_name']:
            result = ASCI_convert(_('System:'))
        else: 
            result = None
    elif index == 1:
        if lcd_options['d_system_name']:
            result = ASCI_convert(options.name)
        else: 
            result = None
    elif index == 2:
        if lcd_options['d_sw_version_date']:
            result = ASCI_convert(_('SW Version:'))
        else: 
            result = None
    elif index == 3:
        if lcd_options['d_sw_version_date']:
            result = ASCI_convert('{} {}'.format(version.ver_str, version.ver_date))
        else: 
            result = None
    elif index == 4:
        if lcd_options['d_ip']:
            result = ASCI_convert(_('My IP is:'))
        else: 
            result = None
    elif index == 5:
        if lcd_options['d_ip']:
            if options.use_ssl or options.use_own_ssl:
                result = ASCI_convert(('https://{}:{}').format(helpers.get_ip(), options.web_port))
            else:
                result = ASCI_convert(('http://{}:{}').format(helpers.get_ip(), options.web_port))
        else: 
            result = None
    elif index == 6:
        if lcd_options['d_port']:
            result = ASCI_convert(_('My Port is:'))
        else: 
            result = None
    elif index == 7:
        if lcd_options['d_port']:
            result = ASCI_convert('{}'.format(options.web_port))
        else: 
            result = None
    elif index == 8:
        if lcd_options['d_cpu_temp']:
            result = ASCI_convert(_('CPU Temperature:'))
        else: 
            result = None
    elif index == 9:
        if lcd_options['d_cpu_temp']:
            result = ASCI_convert('{} {}'.format(helpers.get_cpu_temp(options.temp_unit), options.temp_unit))
        else: 
            result = None
    elif index == 10:
        if lcd_options['d_time_date']:
            result = ASCI_convert(_('Date:') + ' {}'.format(datetime.now().strftime('%d.%m.%Y')))
        else: 
            result = None
    elif index == 11:
        if lcd_options['d_time_date']:
            result = ASCI_convert(_('Time:') + ' {}'.format(datetime.now().strftime('%H:%M:%S')))
        else: 
            result = None
    elif index == 12:
        if lcd_options['d_uptime']:
            result = ASCI_convert(_('System Uptime:'))
        else: 
                result = None
    elif index == 13:
        if lcd_options['d_uptime']:
            result = ASCI_convert(helpers.uptime())
        else: 
            result = None
    elif index == 14:
        if lcd_options['d_rain_sensor']:
            result = ASCI_convert(_('Rain Sensor:'))
        else: 
            result = None
    elif index == 15:
        if lcd_options['d_rain_sensor']:
            if inputs.rain_sensed():
                result = ASCI_convert(_('Active'))
            else:
                result = ASCI_convert(_('Inactive'))
        else: 
            result = None
    elif index == 16:
        if lcd_options['d_last_run']:
            result = ASCI_convert(_('Last Program:'))
        else: 
            result = None
    elif index == 17:
        if lcd_options['d_last_run']:
            finished = [run for run in log.finished_runs() if not run['blocked']]
            if finished:
                str_fin= '{}{}'.format(finished[-1]['program_name'], finished[-1]['start'].strftime(' %d.%m.%Y %H:%M:%S'))
                result = ASCI_convert(str_fin) 
            else:
                result = ASCI_convert(_('None'))
        else: 
            result = None
    elif index == 18:
        if lcd_options['d_pressure_sensor']:
            result = ASCI_convert(_('Pressure Sensor:'))
        else: 
            result = None
    elif index == 19:
        if lcd_options['d_pressure_sensor']:
            try:
                from plugins import pressure_monitor
                state_press = pressure_monitor.get_check_pressure()
                if state_press:
                    result = ASCI_convert(_('Inactive'))
                else:
                    result = ASCI_convert(_('Active'))
            except Exception:
                result = ASCI_convert(_('Not Available'))
        else: 
            result = None
    elif index == 20:
        if lcd_options['d_water_tank_level']:
            result = ASCI_convert(_('Water Tank Level:'))
        else: 
            result = None
    elif index == 21:
        if lcd_options['d_water_tank_level']:
            try:
                from plugins import tank_monitor
                cm = tank_monitor.get_all_values()[0]
                percent = tank_monitor.get_all_values()[1]
                ping = tank_monitor.get_all_values()[2]
                volume = tank_monitor.get_all_values()[3]
                units = tank_monitor.get_all_values()[4]
            except Exception:
                cm = -1
                percent = 0
                ping = -1
                volume = 0
                units = -1

            if cm > 0 and units != -1:
                result = ASCI_convert(_('Level') + ' {}'.format(cm) + _('cm') + ' {}'.format(percent) + _('%') + ' {}'.format(int(volume)))
                if units:
                    result += ASCI_convert(_('liter')) 
                else:
                    result += ASCI_convert(_('m3')) 
            elif units == -1:
                result = ASCI_convert(_('Not Available'))
            else:
                result = ASCI_convert(_('Error - I2C Device Not Found!'))
        else: 
            result = None
    elif index == 22:
        if lcd_options['d_temperature']:
            result = ASCI_convert(_('DS Temperature:'))
        else: 
            result = None
    elif index == 23:
        if lcd_options['d_temperature']:
            try:
                from plugins import air_temp_humi
                air_options = air_temp_humi.plugin_options
                if air_options['ds_enabled']:
                    active_ds = air_temp_humi.DS18B20_active_indexes() if hasattr(air_temp_humi, 'DS18B20_active_indexes') else range(0, air_options['ds_used'])
                    air_result = ''
                    for i in active_ds:
                        air_result += '{}:{} '.format(air_options['label_ds%d' % i], air_temp_humi.DS18B20_read_probe(i))
                    result = ASCI_convert(air_result if air_result else _('DS temperature not use'))
                else:     
                    result = ASCI_convert(_('DS temperature not use'))
            except Exception:
                result = ASCI_convert(_('Not Available'))
        else: 
            result = None
    elif index == 24:
        if lcd_options['d_running_stations']:
            result = ASCI_convert(_('Station running:'))
        else: 
            result = None
    elif index == 25:
        if lcd_options['d_running_stations']:
            if get_active_state()==False:
                result = ASCI_convert(_('Nothing running')) 
            else:
                result = ASCI_convert(get_active_state())
        else:
            result = None
    elif index == 26:
        if lcd_options['d_sched_manu']:
            result = ASCI_convert(_('Control:'))
        else: 
            result = None
    elif index == 27:
        if lcd_options['d_sched_manu']:
            if options.manual_mode:
                result = ASCI_convert(_('Manual mode'))
            else:
                result = ASCI_convert(_('Scheduler'))
        else:
            result = None
    elif index == 28:
        if lcd_options['d_syst_enabl']:
            result = ASCI_convert(_('Scheduler:'))
        else: 
            result = None
    elif index == 29:
        if lcd_options['d_syst_enabl']:
            if options.scheduler_enabled:
                result = ASCI_convert(_('Enabled'))
            else:
                result = ASCI_convert(_('Disabled'))
        else:
            result = None
    ### OSPy sensors ###
    elif index == 30:
        if lcd_options['d_sensors']:
            result = ASCI_convert(_('Sensors:'))
        else: 
            result = None
    elif index == 31:
        if lcd_options['d_sensors']:
            try:
                if sensors.count() > 0:
                    sensor_result = ''
                    for sensor in sensors.get():
                        if sensor.enabled and sensor.manufacturer == 0:                 # pihrt.com sensor
                            sensor_result += sensor.name + ': '
                            if sensor.response == 1:
                                if sensor.sens_type == 1:                               # dry contact
                                    if sensor.last_read_value[4] == 1:
                                        sensor_result += _('Contact Closed')
                                    elif sensor.last_read_value[4] == 0:
                                        sensor_result += _('Contact Open')
                                    else:
                                        sensor_result += _('Probe Error')
                                if sensor.sens_type == 2:                               # leak detector
                                    if sensor.last_read_value[5] != -127:
                                        sensor_result += '{}'.format(sensor.last_read_value[5]) + ' ' + _('l/s')
                                    else:
                                        sensor_result += _('Probe Error')
                                if sensor.sens_type == 3:                               # moisture
                                    if sensor.last_read_value[6] != -127:
                                        sensor_result += '{}'.format(sensor.last_read_value[6]) + _('%')
                                    else:
                                        sensor_result += _('Probe Error')
                                if sensor.sens_type == 4:                               # motion
                                    if sensor.last_read_value[7] != -127:
                                        sensor_result += _('Motion Detected') if int(sensor.last_read_value[7])==1 else _('No Motion')
                                    else:
                                        sensor_result += _('Probe Error')
                                if sensor.sens_type == 5:                               # temperature
                                    if sensor.last_read_value[0] != -127:
                                        sensor_result += '{}'.format(sensor.last_read_value[0])
                                    else:
                                        sensor_result += _('Probe Error')
                                if sensor.sens_type == 6:                               # multi sensor
                                    if sensor.multi_type >= 0 and sensor.multi_type <4: # multi temperature DS1-DS4
                                        if sensor.last_read_value[sensor.multi_type] != -127: 
                                            sensor_result += '{}'.format(sensor.last_read_value[sensor.multi_type])
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 4:                          #  multi dry contact
                                        if sensor.last_read_value[4] != -127:
                                            sensor_result += _('Contact Closed') if int(sensor.last_read_value[4])==1 else _('Contact Open')
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 5:                          #  multi leak detector
                                        if sensor.last_read_value[5] != -127:
                                            sensor_result += '{}'.format(sensor.last_read_value[5]) + ' ' + _('l/s')
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 6:                          #  multi moisture
                                        if sensor.last_read_value[6] != -127:
                                            sensor_result += '{}'.format(sensor.last_read_value[6]) + ' ' + _('%')
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 7:                          #  multi motion
                                        if sensor.last_read_value[7] != -127:
                                            sensor_result += _('Motion Detected') if int(sensor.last_read_value[7])==1 else _('No Motion')
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 8:                          #  multi ultrasonic
                                        if sensor.last_read_value[8] != -127:
                                            get_level = get_tank_cm(sensor.last_read_value[8], sensor.distance_bottom, sensor.distance_top)
                                            get_perc = get_percent(get_level, sensor.distance_bottom, sensor.distance_top)
                                            sensor_result += '{}'.format(get_level) + ' ' +  _('cm') + ' (' + '{}'.format(get_perc) + ' %)'
                                        else:
                                            sensor_result += _('Probe Error')
                                    if sensor.multi_type == 9:                          #  multi soil moisture
                                        err_check = 0
                                        calculate_soil = [0.0]*16
                                        state = [-127]*16
                                        for i in range(0, 16):
                                            if type(sensor.soil_last_read_value[i]) == float:
                                                state[i] = sensor.soil_last_read_value[i]
                                                ### voltage from probe to humidity 0-100% with calibration range (for footer info)
                                                if sensor.soil_invert_probe_in[i]:                                  # probe: rotated state 0V=100%, 3V=0% humidity
                                                    calculate_soil[i] = maping(state[i], float(sensor.soil_calibration_max[i]), float(sensor.soil_calibration_min[i]), 0.0, 100.0)
                                                    calculate_soil[i] = round(calculate_soil[i], 1)                 # round to one decimal point
                                                    calculate_soil[i] = 100.0 - calculate_soil[i]                   # ex: 90% - 90% = 10%, 10% is output in invert probe mode
                                                else:                                                               # probe: normal state 0V=0%, 3V=100%
                                                    calculate_soil[i] = maping(state[i], float(sensor.soil_calibration_min[i]), float(sensor.soil_calibration_max[i]), 0.0, 100.0)
                                                    calculate_soil[i] = round(calculate_soil[i], 1)                 # round to one decimal point
                                                if state[i] > 0.1:
                                                    if sensor.soil_show_in_footer[i]:
                                                        sensor_result += '{} {}% ({}V) '.format(sensor.soil_probe_label[i], round(calculate_soil[i], 2), round(state[i], 2))
                                            else:
                                                err_check += 1
                                        if err_check > 15:
                                            sensor_result += _('Probe Error')
                            else:
                                sensor_result += sensor.name + ': ' + _('No response!')

                        elif sensor.enabled and sensor.manufacturer == 1:                 # shelly.com sensor
                            sensor_result += sensor.name + ': '
                            if sensor.response == 1:
                                if sensor.sens_type == 0:                               ### Voltage ###
                                    sensor_result += _('Voltage') + ': {} '.format(sensor.last_voltage) + _('V')
                                if sensor.sens_type == 1:                               ### Output 1 ###
                                    try:
                                        if sensor.last_read_value[0][0]:
                                            sensor_result += _('Output 1') + ': ' + _('ON')
                                        else:
                                            sensor_result += _('Output 1') + ': ' + _('OFF')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 2:                               ### Output 2 ###
                                    try:
                                        if sensor.last_read_value[0][1]:
                                            sensor_result += _('Output 2') + ': ' + _('ON')
                                        else:
                                            sensor_result += _('Output 2') + ': ' + _('OFF')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 3:                               ### Output 3 ###
                                    try:
                                        if sensor.last_read_value[0][2]:
                                            sensor_result += _('Output 3') + ': ' + _('ON')
                                        else:
                                            sensor_result += _('Output 3') + ': ' + _('OFF')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 4:                               ### Output 4 ###
                                    try:
                                        if sensor.last_read_value[0][3]:
                                            sensor_result += _('Output 4') + ': ' + _('ON')
                                        else:
                                            sensor_result += _('Output 4') + ': ' + _('OFF')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 5:                               ### Temperature 1 ###
                                    try:
                                        sensor_result += _('Temperature 1') + ': {} '.format(sensor.last_read_value[2][0]) + _('°C')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 6:                               ### Temperature 2 ###
                                    try:
                                        sensor_result += _('Temperature 2') + ': {} '.format(sensor.last_read_value[2][1]) + _('°C')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 7:                               ### Temperature 3 ###
                                    try:
                                        sensor_result += _('Temperature 3') + ': {} '.format(sensor.last_read_value[2][2]) + _('°C')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 8:                               ### Temperature 4 ###
                                    try:
                                        sensor_result += _('Temperature 4') + ': {} '.format(sensor.last_read_value[2][3]) + _('°C')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 9:                               ### Temperature 5 ###
                                    try:
                                        sensor_result += _('Temperature 1') + ': {} '.format(sensor.last_read_value[2][4]) + _('°C')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 10:                              ### Power 1 ###
                                    try:
                                        sensor_result += _('Power 1') + ': {} '.format(sensor.last_read_value[1][0]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 11:                              ### Power 2 ###
                                    try:
                                        sensor_result += _('Power 2') + ': {} '.format(sensor.last_read_value[1][1]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 12:                              ### Power 3 ###
                                    try:
                                        sensor_result += _('Power 3') + ': {} '.format(sensor.last_read_value[1][2]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 13:                              ### Power 4 ###
                                    try:
                                        sensor_result += _('Power 4') + ': {} '.format(sensor.last_read_value[1][3]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 14:                              ### Humidity ###
                                    try:
                                        sensor_result += _('Humidity') + ': {} '.format(sensor.last_read_value[3][0]) + _('%RV')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 15:                              ### PV Power 1 ###
                                    try:
                                        sensor_result += _('PV Power 1') + ': {} '.format(sensor.last_read_value[4][0]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 16:                              ### PV Power 2 ###
                                    try:
                                        sensor_result += _('PV Power 2') + ': {} '.format(sensor.last_read_value[4][1]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 17:                              ### PV Power 3 ###
                                    try:
                                        sensor_result += _('PV Power 3') + ': {} '.format(sensor.last_read_value[4][2]) + _('W')
                                    except:
                                        sensor_result += _('Any error')
                                if sensor.sens_type == 18:                              ### Illuminance ###
                                    try:
                                        sensor_result += _('Illuminance') + ': {} '.format(sensor.last_read_value[5][0]) + _('Lx')
                                    except:
                                        sensor_result += _('Any error')
                            else:
                                sensor_result += _('No response!')
                        else:
                            sensor_result += sensor.name + ': ' + _('Disabled')
                        if sensors.count() > 1:
                            sensor_result += ', '
                    result = ASCI_convert(sensor_result)
                else:
                    result = ASCI_convert(_('No sensors available'))
            except Exception:
                result = ASCI_convert(_('Not Available'))
        else: 
            result = None

    ### OSPy sensors ###
    elif index == 32:
        if lcd_options['d_current_tanks']:
            result = ASCI_convert(_('Current Loop Tanks'))
        else: 
            result = None
    elif index == 33:
        if lcd_options['d_current_tanks']:
            try:
                # 4-20mA Loop Tanks Monitor
                from plugins import current_loop_tanks_monitor
                tank_options = current_loop_tanks_monitor.plugin_options
                tank_result = ''
                for i in range(4):
                    label = current_loop_tanks_monitor.tanks['label'][i]
                    level_cm = current_loop_tanks_monitor.tanks['levelCm'][i]
                    level_perc = current_loop_tanks_monitor.tanks['levelPercent'][i]
                    volt = current_loop_tanks_monitor.tanks['voltage'][i]
                    volume = current_loop_tanks_monitor.tanks['volumeLiter'][i]
                    if tank_options['en_tank{}'.format(i+1)]:
                        tank_result += '{}: {:.2f} cm {:.2f} % {:.2f} V {:.2f} L'.format(label, level_cm, level_perc, volt, volume)
                        if i < 3:
                            tank_result += ' '
                    result = ASCI_convert(tank_result)
            except Exception:
                result = ASCI_convert(_('Not Available'))
                log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())
        else: 
            result = None
    elif index == 34:
        if lcd_options['d_wind_speed']:
            result = ASCI_convert(_('Wind Speed') + ':')
        else:
            result = None
    elif index == 35:
        if lcd_options['d_wind_speed']:
            try:
                from plugins import wind_monitor
                actual, maximum, _date_maximum = wind_monitor.get_all_values()
                units = _('km/h') if wind_monitor.wind_options['use_kmh'] else _('m/s')
                if actual == -1 and maximum == -1:
                    result = ASCI_convert(_('Not Available'))
                else:
                    result = ASCI_convert('{:.1f} ({:.1f}) {}'.format(actual, maximum, units))
            except Exception:
                result = ASCI_convert(_('Not Available'))
        else:
            result = None

    return result


def find_lcd_address():
    search_range = {addr: 'PCF8574' for addr in range(32, 40)}
    search_range.update({addr: 'PCF8574A' for addr in range(56, 63)})

    try:
        import smbus

        bus = smbus.SMBus(0 if helpers.get_rpi_revision() == 1 else 1)
        # DF - alter RPi version test fallback to value that works on BBB

        for addr, pcf_type in search_range.items():
            try:
                # bus.write_quick(addr)
                with i2c_transaction():
                    try_io(lambda: bus.read_byte(addr)) #bus.read_byte(addr) # DF - write_quick doesn't work on BBB
                log.info(NAME, _('Found {} on address {}').format(pcf_type, hex(addr)))
                lcd_options['address'] = addr
                with _health_lock:
                    _health_state['last_address_found'] = time.time()
                break
            except Exception:
                pass
        else:
            record_lcd_error(_('Could not find any PCF8574 controller.'))
            log.clear(NAME)
            log.warning(NAME, _('Could not find any PCF8574 controller.'))

    except Exception:
        record_lcd_error(_('Could not import smbus.'))
        log.clear(NAME)
        log.warning(NAME, _('Could not import smbus.'))


def update_lcd(line1, line2=None):
    ### Print messages to LCD 16x2 ###
    global blocker, L1web, L2web

    line1 = lcd_bytes(line1)
    line2 = lcd_bytes(line2)
    L1web = line1
    L2web = line2

    lcd = get_lcd()
    max_position = max(max(len(line1), len(line2)) - LCD_WIDTH, 0)
    position = 0

    try:
        if max_position > 0 and can_use_hardware_scroll(lcd, line1, line2):
            hardware_scroll_lcd(lcd, line1, line2, max_position)
            if lcd_options['address'] != 0:
                record_lcd_success()
            return
        if hasattr(lcd, 'lcd_home'):
            try_io(lambda: lcd.lcd_home())
    except IOError as e:
        if is_i2c_busy_error(e):
            return
        raise

    while not blocker:
        try:
            write_lcd_lines(lcd, lcd_window(line1, position), lcd_window(line2, position))
        except IOError as e:
            if is_i2c_busy_error(e):
                break
            raise
        if position >= max_position:
            break
        position += 1
        time.sleep(LCD_SCROLL_DELAY)
    if lcd_options['address'] != 0:
        record_lcd_success()


def health():
    """Return LCD and I2C state for OSPy Diagnostics."""
    with _health_lock:
        state = dict(_health_state)

    worker_alive = lcd_sender is not None and lcd_sender.is_alive()
    address = int(lcd_options['address'])
    details = {
        _('Worker thread'): _('Running') if worker_alive else _('Stopped'),
        _('I2C address'): hex(address) if address else _('Not found'),
        _('Display type'): str(lcd_options['hw_PCF8574']),
    }
    if state['last_success']:
        details[_('Last successful update')] = datetime_string(
            time.localtime(state['last_success'])
        )
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']

    updated = max(
        state['started'],
        state['last_success'],
        state['last_error'],
        state['last_address_found'],
    )
    if not lcd_options['use_lcd']:
        return {
            'status': 'unknown',
            'summary': _('LCD display plug-in is disabled.'),
            'details': details,
            'updated': updated,
        }
    if not worker_alive:
        return {
            'status': 'error',
            'summary': _('Stopped'),
            'details': details,
            'updated': updated,
        }
    if not address:
        return {
            'status': 'warning',
            'summary': _('Could not find any PCF8574 controller.'),
            'details': details,
            'updated': updated,
        }
    if state['last_error'] > state['last_success']:
        return {
            'status': 'warning' if state['last_error_busy'] else 'error',
            'summary': state['last_error_message'],
            'details': details,
            'updated': updated,
        }
    if not state['last_success']:
        return {
            'status': 'warning',
            'summary': _('Waiting for the first LCD update.'),
            'details': details,
            'updated': updated,
        }
    return {
        'status': 'ok',
        'summary': _('LCD display is responding.'),
        'details': details,
        'updated': updated,
    }


def mobile_status():
    result = health()
    return {'status': result.get('status', 'unknown'),
            'title': _('LCD Display'), 'summary': result.get('summary', ''),
            'updated': datetime_string()}


def mobile_cards(**_kwargs):
    result = health()
    metrics = [
        {'id': 'lcd_{}'.format(index), 'label': label,
         'value': value, 'unit': ''}
        for index, (label, value) in enumerate(result.get('details', {}).items())
    ]
    metrics.extend([
        {'id': 'line_1', 'label': _('Line 1'), 'value': L1web or '', 'unit': ''},
        {'id': 'line_2', 'label': _('Line 2'), 'value': L2web or '', 'unit': ''},
    ])
    return [{'id': 'lcd_status', 'kind': 'metrics',
             'title': _('LCD display'), 'metrics': metrics}]

def notify_rebooted(name, **kw):
    ### Reboot Linux HW software ###
    if lcd_options['d_notify']:
        try:
            global L1web, L2web
            block_lcd_updates(60)
            log.info(NAME, datetime_string() + ': ' + _('System rebooting'))
            if lcd_options['address'] == 0:
                find_lcd_address()
            if lcd_options['address'] != 0:
                from . import pylcd  # Library for LCD 16x2 PCF8574
                lcd = pylcd.lcd(lcd_options['address'], 0 if helpers.get_rpi_revision() == 1 else 1, lcd_options['hw_PCF8574']) # (address, bus, hw version for expander)
                # DF - alter RPi version test fallback to value that works on BBB
            else:
                lcd = dummy_lcd

            try_io(lambda: lcd.lcd_clear())    
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('System Linux')), 1))
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('Rebooting')), 2))
            L1web = ASCI_convert(_('System Linux'))
            L2web = ASCI_convert(_('Rebooting'))
        except Exception as e:
            if is_i2c_busy_error(e):
                log_i2c_busy()
            else:
                log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())

def notify_restarted(name, **kw):
    ### Restarted OSPy ###
    if lcd_options['d_notify']:
        try:
            global L1web, L2web
            block_lcd_updates(15)
            log.info(NAME, datetime_string() + ': ' + _('System restarting'))
            if lcd_options['address'] == 0:
                find_lcd_address()
            if lcd_options['address'] != 0:
                from . import pylcd  # Library for LCD 16x2 PCF8574
                lcd = pylcd.lcd(lcd_options['address'], 0 if helpers.get_rpi_revision() == 1 else 1, lcd_options['hw_PCF8574']) # (address, bus, hw version for expander)
                # DF - alter RPi version test fallback to value that works on BBB
            else:
                lcd = dummy_lcd

            try_io(lambda: lcd.lcd_clear())
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('System OSPy')), 1))
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('Rebooting')), 2))
            L1web = ASCI_convert(_('System OSPy'))
            L2web = ASCI_convert(_('Rebooting'))
        except Exception as e:
            if is_i2c_busy_error(e):
                log_i2c_busy()
            else:
                log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())

def notify_poweroff(name, **kw):
    ### Power off Linux HW ###
    if lcd_options['d_notify']:    
        try:
            global L1web, L2web
            block_lcd_updates(60)
            log.info(NAME, datetime_string() + ': ' + _('System poweroff'))
            if lcd_options['address'] == 0:
                find_lcd_address()
            if lcd_options['address'] != 0:
                from . import pylcd  # Library for LCD 16x2 PCF8574
                lcd = pylcd.lcd(lcd_options['address'], 0 if helpers.get_rpi_revision() == 1 else 1, lcd_options['hw_PCF8574']) # (address, bus, hw version for expander)
                # DF - alter RPi version test fallback to value that works on BBB
            else:
                lcd = dummy_lcd

            try_io(lambda: lcd.lcd_clear())
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('System Linux')), 1))
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('Power off')), 2))
            L1web = ASCI_convert(_('System Linux'))
            L2web = ASCI_convert(_('Power off'))
        except Exception as e:
            if is_i2c_busy_error(e):
                log_i2c_busy()
            else:
                log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())

def notify_ospyupdate(name, **kw):
    ### OSPy new version available ###
    if lcd_options['d_notify']:
        try:
            global L1web, L2web
            block_lcd_updates(15)
            log.info(NAME, datetime_string() + ': ' + _('System OSPy Has Update'))
            if lcd_options['address'] == 0:
                find_lcd_address()
            if lcd_options['address'] != 0:
                from . import pylcd  # Library for LCD 16x2 PCF8574
                lcd = pylcd.lcd(lcd_options['address'], 0 if helpers.get_rpi_revision() == 1 else 1, lcd_options['hw_PCF8574']) # (address, bus, hw version for expander)
                # DF - alter RPi version test fallback to value that works on BBB
            else:
                lcd = dummy_lcd

            try_io(lambda: lcd.lcd_clear())
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('System OSPy')), 1))
            try_io(lambda: lcd.lcd_puts(ASCI_convert(_('Has Update')), 2))
            L1web = ASCI_convert(_('System OSPy'))
            L2web = ASCI_convert(_('Has Update'))
        except Exception as e:
            if is_i2c_busy_error(e):
                log_i2c_busy()
            else:
                log.error(NAME, _('LCD display plug-in:') + '\n' + traceback.format_exc())

################################################################################
# Web pages:                                                                   #
################################################################################
class settings_page(ProtectedPage):
    ### Load an html page for entering lcd adjustments ###

    def GET(self):
        global lcd_sender

        qdict = web.input()
        refind = helpers.get_input(qdict, 'refind', False, lambda x: True)
        if lcd_sender is not None and refind:
            verify_csrf(qdict)
            reset_lcd_cache()
            lcd_options['address'] = 0
            log.clear(NAME)
            log.info(NAME, _('I2C address has re-finded.'))
            find_lcd_address()

        return self.plugin_render.lcd_display(lcd_options, log.events(NAME))
 
    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        lcd_options.web_update(qdict)
        reset_lcd_cache()
        if lcd_sender is not None:
            lcd_sender.update()
        raise web.seeother(plugin_url(settings_page), True)  

class help_page(ProtectedPage):
    ### Load an html page for help ###

    def GET(self):
        return self.plugin_render.lcd_display_help()

class settings_json(ProtectedPage):
    ### Returns plugin settings in JSON format ###

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(lcd_options)

class lcd_json(ProtectedPage):
    """Returns seconds LCD state in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        global L1web, L2web
        data = {}
        data['L1'] = L1web.decode('utf8') if isinstance(L1web, bytes) else L1web
        data['L2'] = L2web.decode('utf8') if isinstance(L2web, bytes) else L2web
        return json.dumps(data)

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(_health_state, ('started', 'last_success', 'last_error', 'last_error_busy', 'last_address_found'), _health_lock)
    return snapshot('lcd_display', enabled=lcd_options.get('use_lcd', False), running=alive(lcd_sender), state=state,
                    data={'lines': [L1web, L2web], 'updates_blocked': blocker}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Both cached LCD lines, blocked-update state, last write and I2C error timestamps.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
