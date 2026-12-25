# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'

import json
import time
import traceback
import web
import subprocess
import os
import mimetypes

from blinker import signal

from ospy.stations import stations
from ospy.options import options
from ospy.helpers import datetime_string, verify_csrf
from ospy import helpers 
from ospy.log import log
from threading import Lock
from plugins import PluginOptions, plugin_url, plugin_data_dir
from ospy.webpages import ProtectedPage


NAME = 'Modbus Stations'     ### name for plugin in plugin manager ###
MENU =  _('Package: Modbus Stations')
LINK = 'settings_page'       ### link for page in plugin manager ###
SERIAL_TIMEOUT = 1
SERIAL_WRITE_TIMEOUT = 1
MODBUS_RESPONSE_DELAY = 0.2
MODBUS_COMMAND_DELAY = 0.05
MAX_LOG_ENTRIES = 200
ERROR_LOG_THROTTLE = 300

serial_lock = Lock()
health_lock = Lock()
_last_error_log = {}
health_state = {
    'last_success': 0,
    'last_error': 0,
    'last_error_message': '',
    'last_command': '',
}

plugin_options = PluginOptions(
    NAME,
    {'use_control': False,
     'use_log': False,
     'port': '/dev/ttyUSB0',
     'baud': 9600,
     'nr_boards': 1 
    }
)

try:
    import serial
    ser_test = True
except:
    ser_test = False
    log.error(NAME, _('Serial not found. Use: sudo apt install python3-serial.'))
    pass

################################################################################
# Main function loop:                                                          #
################################################################################

class Sender:
    def __init__(self):
        self.status = {}
        self.receivers = []
        self.update()

    def stop(self):
        self._disconnect()

    def update(self):
        self._disconnect()
        if plugin_options['use_control']:  # if plugin is enabled
            log.clear(NAME)
            if not ser_test:
                log.error(NAME, _('Serial not found. Requires to be installed in to the Linux system. Use: sudo apt install python3-serial and restart ospy!'))
            else:    
                log.info(NAME, _('Modbus Stations enabled.'))
            try:
                self.receivers = [
                    (signal('station_on'), on_station_on),
                    (signal('station_off'), on_station_off),
                    (signal('station_clear'), on_station_clear),
                ]
                for event_signal, receiver in self.receivers:
                    event_signal.connect(receiver)
            except Exception:
                record_serial_error(traceback.format_exc())
                log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
        else:
            log.clear(NAME)
            log.info(NAME, _('Modbus Stations is disabled.'))

    def _disconnect(self):
        for event_signal, receiver in self.receivers:
            event_signal.disconnect(receiver)
        self.receivers = []

sender = None

################################################################################
# Helper functions:                                                            #
################################################################################

### start ###
def start():
    global sender
    if sender is None:
        sender = Sender()
 
### stop ###
def stop():
    global sender
    if sender is not None:
        sender.stop()
        sender = None


def record_serial_success(command):
    with health_lock:
        health_state['last_success'] = time.time()
        health_state['last_error_message'] = ''
        health_state['last_command'] = command


def record_serial_error(message):
    with health_lock:
        health_state['last_error'] = time.time()
        health_state['last_error_message'] = str(message).splitlines()[-1]


def health():
    """Return serial dependency, receiver and latest Modbus command state."""
    with health_lock:
        state = dict(health_state)
    receiver_count = len(sender.receivers) if sender is not None else 0
    details = {
        _('Lifecycle'): _('Started') if sender is not None else _('Stopped'),
        _('Serial port'): plugin_options['port'],
        _('Baud rate'): plugin_options['baud'],
        _('Relay boards'): plugin_options['nr_boards'],
        _('Signal receivers'): receiver_count,
        _('Last successful command'): (
            datetime_string(time.localtime(state['last_success']))
            if state['last_success'] else _('Not available')
        ),
    }
    if state['last_command']:
        details[_('Last command')] = state['last_command']
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not plugin_options['use_control']:
        return {
            'status': 'unknown',
            'summary': _('Modbus Stations is disabled.'),
            'details': details,
        }
    if sender is None:
        return {
            'status': 'error',
            'summary': _('Modbus Stations is stopped.'),
            'details': details,
        }
    if not ser_test:
        return {
            'status': 'error',
            'summary': _('Serial not found. Requires to be installed in to the Linux system. Use: sudo apt install python3-serial and restart ospy!'),
            'details': details,
        }
    if receiver_count != 3:
        return {
            'status': 'error',
            'summary': _('Modbus station signal receivers are disconnected.'),
            'details': details,
        }
    if state['last_error'] and state['last_error'] >= state['last_success']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if not state['last_success']:
        return {
            'status': 'warning',
            'summary': _('Waiting for the first Modbus station command.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Modbus station commands are being sent successfully.'),
        'details': details,
    }


def Compute_address_and_out(station_nr):
    ### compute address and output from input number. Ex: sr=0 -> adr=1, out=0. sr=8 -> adr=2, out=1... ###
    adr = 0
    out = 0
    num = int(station_nr)
    if num < 8:
        adr = 1
        out = station_nr
    else:
        adr = int(num/8)
        out = (num - (adr * 8))
        adr = adr+1
    return adr, out


def log_modbus_problem(key, message):
    now = time.time()
    last = _last_error_log.get(key, 0)
    if now - last >= ERROR_LOG_THROTTLE:
        _last_error_log[key] = now
        log.error(NAME, message)


def open_serial_port():
    if not ser_test:
        return None
    try:
        try:
            return serial.Serial(
                plugin_options['port'],
                plugin_options['baud'],
                timeout=SERIAL_TIMEOUT,
                write_timeout=SERIAL_WRITE_TIMEOUT
            )
        except TypeError:
            return serial.Serial(plugin_options['port'], plugin_options['baud'], timeout=SERIAL_TIMEOUT)
    except Exception as err:
        message = _('Unable to open serial port') + ' {}: {}'.format(plugin_options['port'], err)
        record_serial_error(message)
        log_modbus_problem('serial_open', message)
        return None


def on_station_on(name, **kw):
    """ Send CMD to ON when core program signals in station state."""
    try:
        index = int(kw["txt"])
        log.clear(NAME)
        log.info(NAME, _('Station {} change to ON').format(index+1))
        if plugin_options['nr_boards'] == 1: # relay 1-8, adr 1
            Send_data(address=0x01, command=0x05, relay_nr=int(index), state='on')
        else:
            adr, out = Compute_address_and_out(index)
            Send_data(address=adr, command=0x05, relay_nr=int(out), state='on')
    except:
        log_modbus_problem('station_on', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


def on_station_off(name, **kw):
    """ Send CMD to OFF when core program signals in station state."""
    try:
        index = int(kw["txt"])
        log.clear(NAME)
        log.info(NAME, _('Station {} change to OFF').format(index+1))
        if plugin_options['nr_boards'] == 1: # relay 1-8, adr 1
            Send_data(address=0x01, command=0x05, relay_nr=int(index), state='off')
        else:
            adr, out = Compute_address_and_out(index)
            Send_data(address=adr, command=0x05, relay_nr=int(out), state='off')
    except:
        log_modbus_problem('station_off', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


def on_station_clear(name, **kw):
    """ Send all CMD to OFF when core program signals in station state."""
    try:
        log.clear(NAME)
        log.info(NAME, _('All station change to OFF'))
        for i in range(plugin_options['nr_boards']*8):
            adr, out = Compute_address_and_out(i)
            Send_data(address=adr, command=0x05, relay_nr=int(out), state='off')
            time.sleep(MODBUS_COMMAND_DELAY)
    except:
        log_modbus_problem('station_clear', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


def read_log():
    """Read log data from json file."""
    log_path = os.path.join(plugin_data_dir(), 'log.json')
    if not os.path.exists(log_path):
        return []
    try:
        with open(log_path) as logf:
            return json.load(logf)
    except Exception:
        log_modbus_problem('read_log', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
        return []


def write_log(json_data):
    """Write data to log json file."""
    try:
        with open(os.path.join(plugin_data_dir(), 'log.json'), 'w') as outfile:
            json.dump(json_data, outfile)
    except:
        log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())


def update_log(cmd, status):
    """Update data in json files."""
    try:
        try:
            log_data = read_log()
        except:   
            write_log([])
            log_data = read_log()

        from datetime import datetime 

        data = {}
        data['cmd'] = cmd
        data['status'] = status
        data['datetime'] = datetime_string()

        log_data.insert(0, data)
        log_data = log_data[:MAX_LOG_ENTRIES]
        write_log(log_data)
    except:
        log_modbus_problem('update_log', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])


""" Table of CRC values for highâ€“order byte """
CRCTableHigh = [
  0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81,
  0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0,
  0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01,
  0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41,
  0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81,
  0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0,
  0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01,
  0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40,
  0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81,
  0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0,
  0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01,
  0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41,
  0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81,
  0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0,
  0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01,
  0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81, 0x40, 0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41,
  0x00, 0xC1, 0x81, 0x40, 0x01, 0xC0, 0x80, 0x41, 0x01, 0xC0, 0x80, 0x41, 0x00, 0xC1, 0x81,
  0x40
]


""" Table of CRC values for lowâ€“order byte """
CRCTableLow = [
  0x00, 0xC0, 0xC1, 0x01, 0xC3, 0x03, 0x02, 0xC2, 0xC6, 0x06, 0x07, 0xC7, 0x05, 0xC5, 0xC4,
  0x04, 0xCC, 0x0C, 0x0D, 0xCD, 0x0F, 0xCF, 0xCE, 0x0E, 0x0A, 0xCA, 0xCB, 0x0B, 0xC9, 0x09,
  0x08, 0xC8, 0xD8, 0x18, 0x19, 0xD9, 0x1B, 0xDB, 0xDA, 0x1A, 0x1E, 0xDE, 0xDF, 0x1F, 0xDD,
  0x1D, 0x1C, 0xDC, 0x14, 0xD4, 0xD5, 0x15, 0xD7, 0x17, 0x16, 0xD6, 0xD2, 0x12, 0x13, 0xD3,
  0x11, 0xD1, 0xD0, 0x10, 0xF0, 0x30, 0x31, 0xF1, 0x33, 0xF3, 0xF2, 0x32, 0x36, 0xF6, 0xF7,
  0x37, 0xF5, 0x35, 0x34, 0xF4, 0x3C, 0xFC, 0xFD, 0x3D, 0xFF, 0x3F, 0x3E, 0xFE, 0xFA, 0x3A,
  0x3B, 0xFB, 0x39, 0xF9, 0xF8, 0x38, 0x28, 0xE8, 0xE9, 0x29, 0xEB, 0x2B, 0x2A, 0xEA, 0xEE,
  0x2E, 0x2F, 0xEF, 0x2D, 0xED, 0xEC, 0x2C, 0xE4, 0x24, 0x25, 0xE5, 0x27, 0xE7, 0xE6, 0x26,
  0x22, 0xE2, 0xE3, 0x23, 0xE1, 0x21, 0x20, 0xE0, 0xA0, 0x60, 0x61, 0xA1, 0x63, 0xA3, 0xA2,
  0x62, 0x66, 0xA6, 0xA7, 0x67, 0xA5, 0x65, 0x64, 0xA4, 0x6C, 0xAC, 0xAD, 0x6D, 0xAF, 0x6F,
  0x6E, 0xAE, 0xAA, 0x6A, 0x6B, 0xAB, 0x69, 0xA9, 0xA8, 0x68, 0x78, 0xB8, 0xB9, 0x79, 0xBB,
  0x7B, 0x7A, 0xBA, 0xBE, 0x7E, 0x7F, 0xBF, 0x7D, 0xBD, 0xBC, 0x7C, 0xB4, 0x74, 0x75, 0xB5,
  0x77, 0xB7, 0xB6, 0x76, 0x72, 0xB2, 0xB3, 0x73, 0xB1, 0x71, 0x70, 0xB0, 0x50, 0x90, 0x91,
  0x51, 0x93, 0x53, 0x52, 0x92, 0x96, 0x56, 0x57, 0x97, 0x55, 0x95, 0x94, 0x54, 0x9C, 0x5C,
  0x5D, 0x9D, 0x5F, 0x9F, 0x9E, 0x5E, 0x5A, 0x9A, 0x9B, 0x5B, 0x99, 0x59, 0x58, 0x98, 0x88,
  0x48, 0x49, 0x89, 0x4B, 0x8B, 0x8A, 0x4A, 0x4E, 0x8E, 0x8F, 0x4F, 0x8D, 0x4D, 0x4C, 0x8C,
  0x44, 0x84, 0x85, 0x45, 0x87, 0x47, 0x46, 0x86, 0x82, 0x42, 0x43, 0x83, 0x41, 0x81, 0x80,
  0x40
]


def ModbusCRC(data):
    """ Compute CRC from first 6 byte """
    crcHigh = 0xff;
    crcLow = 0xff; 
    index = 0;
    for byte in data:
        if byte is not None:
            index = crcLow ^ byte
            crcLow  = crcHigh ^ CRCTableHigh[index]
            crcHigh = CRCTableLow[index]
        else:
            return 0

    return (crcHigh << 8 | crcLow)


def Send_data(address=0x01, command=0x05, relay_nr=0, state='off'):
    cmd = [0]*8
    s = None
    try:
        if not ser_test:
            message = _('Serial not found. Use: sudo apt install python3-serial.')
            record_serial_error(message)
            return False
        s = open_serial_port()

        if s is not None:    
            cmd[0] = address  # 0 x 00 is broadcast addressďĽ› 0x01-0xFF are device addresses (Device address is 01 by default)
            cmd[1] = command  # Command for controlling Relay
            cmd[2] = 0        # The register address of controlled Relay, 0x0000 - 0x0008 (in relay mode)
            cmd[3] = relay_nr # Output relay 1-8 (in single mode)
            msg = ''
            if state == 'on':
                cmd[4] = 0xFF # Command 0xFF = ON,
                msg = _('ON') 
            if state == 'off':
                cmd[4] = 0x00 # Command 0x0 = OFF
                msg = _('OFF')
            if state == 'flip':
                cmd[4] = 0x55 # Command 0x55 = Flip relay
                msg = _('FLIP')
            cmd[5] = 0
            crc = ModbusCRC(cmd[0:6]) # CRC from first 6 byte
            cmd[6] = crc & 0xFF
            cmd[7] = crc >> 8
            with serial_lock:
                s.write(cmd)
            status = _('Addr: {} Out: {} To: {}.').format(address, relay_nr, msg)
            update_log(cmd, status)
            record_serial_success(status)
            time.sleep(MODBUS_COMMAND_DELAY)
            return True
        return False

    except Exception:
        message = _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1]
        record_serial_error(message)
        log_modbus_problem('send_data', message)
        status = _('Error: {}').format(traceback.format_exc().splitlines()[-1])
        update_log(cmd, status)
        return False
    finally:
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

def Read_address():
    # https://www.waveshare.com/wiki/Modbus_RTU_Relay
    # CommandďĽš00 03 40 00 00 01 90 1B
    # 00    Device address  0 x 00 is the boradcast addressďĽ›0 x 01-0 x FF are device addresses
    # 03    03 Command, Read Device address 
    # 40 00 Command register 0 x 0200: Read software revisionďĽŚ0 x 0040: Read device address 
    # 00 01 Device address  Device address
    # 90 1B CRC16, The CRC16 checksum of the first six bytes.
    cmd = [0]*8 
    try:
        s = None
        try:
            if ser_test:
                s = open_serial_port()
        except Exception:
            log.info(NAME, _('No such file or directory'))
            pass
            return -1

        if s is not None:
            # writing
            cmd = [0]*8
            cmd[0] = 0x00
            cmd[1] = 0x03
            cmd[2] = 0x40
            cmd[3] = 0x00
            cmd[4] = 0x00
            cmd[5] = 0x01
            crc = ModbusCRC(cmd[0:6])             # CRC from first 6 byte
            cmd[6] = crc & 0xFF
            cmd[7] = crc >> 8
            status = _('Address request...')
            update_log(cmd, status)
            with serial_lock:
                s.write(cmd)
            time.sleep(MODBUS_RESPONSE_DELAY)
            
            # reading
            rx_raw = s.read(7)                    # read 7 byte from serial
            if rx_raw:
                rx_list = list(rx_raw)            # raw string to array
                status = _('Incomming data...')
                update_log(rx_list, status)
                crc = ModbusCRC(rx_list[0:5])     # CRC from first 6 byte
                cmd[6] = crc & 0xFF
                cmd[7] = crc >> 8
                if len(rx_list) >= 7 and rx_list[5] == cmd[6] and rx_list[6] == cmd[7]: # crc check
                    status = _('Found address') + ': {}.'.format(rx_list[0])
                    update_log(rx_list, status)
                    s.close()
                    return rx_list[0]
                else:
                    status = _('CRC not match!')
                    update_log(rx_list, status)

            s.close()
            return -1
        else:
            return -1

    except Exception:
        log_modbus_problem('read_address', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
        status = _('Error: {}').format(traceback.format_exc().splitlines()[-1])
        update_log(cmd, status)
        pass
        return -1

def Read_firmware_version(address=0x01):
    # https://www.waveshare.com/wiki/Modbus_RTU_Relay
    # CommandďĽš 00 03 80 00 00 01
    cmd = [0]*8 
    try:
        s = None
        try:
            s = open_serial_port()
        except:
            log.info(NAME, _('No such file or directory') + ': {}'.format(plugin_options['port']))
            pass
            return -1

        if s is not None:
            # writing
            cmd[0] = address
            cmd[1] = 0x03
            cmd[2] = 0x80
            cmd[3] = 0x00
            cmd[4] = 0x00
            cmd[5] = 0x01
            crc = ModbusCRC(cmd[0:6])             # CRC from first 6 byte
            cmd[6] = crc & 0xFF
            cmd[7] = crc >> 8
            status = _('Firmware request...')
            update_log(cmd, status)
            with serial_lock:
                s.write(cmd)
                time.sleep(MODBUS_RESPONSE_DELAY)

            # reading
            rx_raw = s.read(7)                    # read 7 byte from serial
            if rx_raw:
                rx_list = list(rx_raw)            # raw string to array
                status = _('Incomming data...')
                update_log(rx_list, status)
                # for example: 0 x 00C8 = 200 = V2.00
                if len(rx_list) < 5:
                    s.close()
                    return -1
                fw = (rx_list[3] + rx_list[4]) / 100
                status = _('Firmware is') + ': {}.'.format(fw)
                s.close()
                return fw

            s.close()
            return -1
        else:
            return -1

    except Exception:
        log_modbus_problem('firmware_version', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
        status = _('Error: {}').format(traceback.format_exc().splitlines()[-1])
        update_log(cmd, status)
        pass
        return -1

def Write_address(address):
    cmd = [0]*8
    # https://www.waveshare.com/wiki/Modbus_RTU_Relay
    # CommandďĽš00 06 40 00 00 01 5C 1B
    # Byte    Meaning     Description
    # 00      Device address  0 x 00 is the boradcast addressďĽ›0 x 01-0 x FF are device addresses
    # 06      06 Command  Set baud rate or device address
    # 40 00   Command register    0 x 2000: Set baud rateďĽŚ0 x 4000: Set device address
    # 00 01   Device address  The device address,0 x 0001-0 x 00FF
    # 5C 1B   CRC16   The CRC16 checksum of the first six bytes.  
    try:
        s = None
        try:
            s = open_serial_port()
        except:
            log.info(NAME, _('No such file or directory') + ': {}'.format(plugin_options['port']))
            if s is not None:
                s.close()

        if s is not None:
            # writing  
            cmd[0] = 0x00
            cmd[1] = 0x06
            cmd[2] = 0x40
            cmd[3] = 0x00
            cmd[4] = 0x00
            cmd[5] = address
            crc = ModbusCRC(cmd[0:6]) # CRC from first 6 byte
            cmd[6] = crc & 0xFF
            cmd[7] = crc >> 8
            status = _('Set device address {}.').format(address)
            update_log(cmd, status)
            with serial_lock:
                s.write(cmd)
            s.close()
            time.sleep(MODBUS_RESPONSE_DELAY)

    except Exception:
        log_modbus_problem('write_address', _('Modbus Stations plug-in') + ': ' + traceback.format_exc().splitlines()[-1])
        status = _('Error: {}').format(traceback.format_exc().splitlines()[-1])
        update_log(cmd, status)
        pass

################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for entering adjustments."""

    def GET(self):
        try:
            global sender
            qdict = web.input()
            show = helpers.get_input(qdict, 'show', False, lambda x: True)
            program = helpers.get_input(qdict, 'program', False, lambda x: True)

            if sender is not None and show:
                raise web.seeother(plugin_url(log_page), True)

            if sender is not None and program:
                raise web.seeother(plugin_url(address_page), True)

            return self.plugin_render.modbus_stations(plugin_options, log.events(NAME))
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> settings_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            qdict = web.input()
            verify_csrf(qdict)
            plugin_options.web_update(qdict)
            if sender is not None:
                sender.update()
            raise web.seeother(plugin_url(settings_page), True)
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> settings_page POST')
            return self.core_render.notice('/', msg)


class address_page(ProtectedPage):
    """html page for programming address."""

    def GET(self):
        try:
            global sender
            qdict = web.input()
            adr_btn = helpers.get_input(qdict, 'adr', False, lambda x: True)
            find_btn = helpers.get_input(qdict, 'find', False, lambda x: True)

            log.clear(NAME)

            if sender is not None and adr_btn:
                verify_csrf(qdict)
                adr = int(qdict['adr'])
                Write_address(adr)
                log.info(NAME, _('The address that should have been set on the device') + ': {}.'.format(adr))
                log.info(NAME, _('Now I will try to load the address after programming...'))
                find_btn = True

            if sender is not None and find_btn:
                verify_csrf(qdict)
                find_adr = int(Read_address())
                if find_adr > 0:
                    log.info(NAME, _('Found device on address') + ': {}.'.format(find_adr))
                    fw = Read_firmware_version(int(find_adr))
                    if fw > 0:
                        log.info(NAME, _('Firmware is') + ': {}.'.format(fw))
                    else:
                        log.info(NAME, _('Not Read firmware from device.'))
                else:
                    log.info(NAME, _('Not Found any address or device.'))

            return self.plugin_render.modbus_stations_address(plugin_options, log.events(NAME))
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> address_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            verify_csrf()
            raise web.seeother(plugin_url(address_page), True)
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> address_page POST')
            return self.core_render.notice('/', msg)


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.modbus_stations_help()
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> help_page GET')
            return self.core_render.notice('/', msg)


class log_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            qdict = web.input()
            delete = helpers.get_input(qdict, 'delete', False, lambda x: True)
            if sender is not None and delete:
                verify_csrf(qdict)
                write_log([])
                log.info(NAME, _('Deleted all log files OK'))
                raise web.seeother(plugin_url(settings_page), True)

            return self.plugin_render.modbus_stations_log(read_log())
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> log_page GET')
            return self.core_render.notice('/', msg)


class settings_json(ProtectedPage): 
    """Returns plugin settings in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            return json.dumps(plugin_options)
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            return {}


class log_json(ProtectedPage):
    """Returns data in JSON format."""

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        try:
            return json.dumps(read_log())
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            return {}


class log_csv(ProtectedPage):
    """Simple Log API"""

    def GET(self):
        try:
            data = "Date/Time; Command; State \n"
            log_file = read_log()
            for interval in log_file:
                data += '; '.join([
                    interval['datetime'],
                    '{}'.format(interval['cmd']),
                    '{}'.format(interval['status']),
                ]) + '\n'

            content = mimetypes.guess_type(os.path.join(plugin_data_dir(), 'log.json')[0])
            web.header('Access-Control-Allow-Origin', '*')
            web.header('Content-type', content) 
            web.header('Content-Disposition', 'attachment; filename="modbus_stations_log.csv"')
            return data
        except:
            log.error(NAME, _('Modbus Stations plug-in') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('modbus_stations -> log_csv GET')
            return self.core_render.notice('/', msg)

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(health_state, ('last_success', 'last_error'), health_lock)
    return snapshot('modbus_stations', enabled=plugin_options.get('use_control', False), running=alive(sender), state=state,
                    data=select(plugin_options, ('nr_boards', 'baud')), measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Configured output-board count/baud rate, communication worker and last successful transaction/error timestamps.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
