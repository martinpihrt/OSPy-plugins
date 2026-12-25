# -*- coding: utf-8 -*-
__author__ = 'Martin Pihrt'
# this plugins print system info os on web 

import platform
from collections import OrderedDict
import glob
import importlib.util
import shutil

import traceback
from ospy import helpers
from ospy.helpers import verify_csrf
from ospy.webpages import ProtectedPage
from ospy.options import options
import subprocess
import shlex
from ospy.log import log
from ospy.i2c_guard import i2c_transaction

import web


NAME = 'System Information'
MENU =  _('Package: System Information')
LINK = 'status_page'
I2C_SCAN_TIMEOUT = 0.2
I2C_SCAN_SETTLE_TIME = 0.0


################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    pass


def stop():
    pass


def health():
    """Return availability of the system-information data sources."""
    optional_sources = {
        _('I2C support'): importlib.util.find_spec('smbus') is not None,
        'lsusb': shutil.which('lsusb') is not None,
        'ps': shutil.which('ps') is not None,
    }
    unavailable = [
        name for name, available in optional_sources.items() if not available
    ]
    details = {
        _('Platform'): platform.platform(),
        _('Optional sources available'): '{}/{}'.format(
            len(optional_sources) - len(unavailable), len(optional_sources)
        ),
    }
    if unavailable:
        details[_('Unavailable optional sources')] = ', '.join(unavailable)
    return {
        'status': 'warning' if unavailable else 'ok',
        'summary': (
            _('Some optional system information is unavailable.')
            if unavailable else _('System information is available.')
        ),
        'details': details,
    }


def mobile_status():
    result = health()
    return {
        'status': result.get('status', 'unknown'),
        'title': _('System Information'),
        'summary': result.get('summary', ''),
        'updated': helpers.datetime_string(),
    }


def mobile_cards(**_kwargs):
    """Return inexpensive read-only system values without running an I2C scan."""
    meminfo = helpers.get_meminfo()
    metrics = [
        {'id': 'platform', 'label': _('Platform'), 'value': platform.platform(), 'unit': ''},
        {'id': 'python', 'label': _('Python'), 'value': platform.python_version(), 'unit': ''},
        {'id': 'uptime', 'label': _('Uptime'), 'value': helpers.uptime(), 'unit': ''},
        {'id': 'cpu_temperature', 'label': _('CPU temp'),
         'value': helpers.get_cpu_temp(options.temp_unit), 'unit': '°{}'.format(options.temp_unit)},
        {'id': 'cpu_usage', 'label': _('CPU usage'), 'value': helpers.get_cpu_usage(), 'unit': '%'},
        {'id': 'memory_total', 'label': _('Total memory'), 'value': meminfo.get('MemTotal', ''), 'unit': ''},
        {'id': 'memory_free', 'label': _('Free memory'), 'value': meminfo.get('MemFree', ''), 'unit': ''},
        {'id': 'ip_address', 'label': _('IP address'), 'value': helpers.get_ip(), 'unit': ''},
        {'id': 'mac_address', 'label': _('MAC adress'), 'value': helpers.get_mac(), 'unit': ''},
    ]
    return [{'id': 'overview', 'title': _('System overview'),
             'metrics': metrics, 'series': []}]

def get_overview():
    """Returns the info data as a list of lines."""
    result = []
    try:
        meminfo = helpers.get_meminfo()
        netdevs = helpers.get_netdevs()
        about_hw = None
        try:
            about_hw = helpers.get_rpi_revision_codes()
            result.append(_('Hardware') + ': {}'.format(about_hw[4]))
        except:
            pass
        
        result.append(_('System release') + ': {}'.format(platform.release()))
        result.append(_('System name') + ': {}'.format(platform.system()))
        result.append(_('Node') + ': {}'.format(platform.node()))
        result.append(_('Machine') + ': {}'.format(platform.machine()))
        try:       # python > 3.9
            import distro
            result.append(_('Distribution') + ': {} {} {}'.format(distro.linux_distribution()[0], distro.linux_distribution()[1], distro.linux_distribution()[2]))
        except:    # python <= 3.9
            result.append(_('Distribution') + ': {} {}'.format(platform.linux_distribution()[0], platform.linux_distribution()[1]))
            pass
        result.append(_('Total memory') + ': {}'.format(meminfo['MemTotal']))
        result.append(_('Free memory') + ': {}'.format(meminfo['MemFree']))
        result.append(_('Python') + ': {}'.format(platform.python_version()))
        if netdevs:
            for dev, info in netdevs.items():
                result.append(_('{}: Rx={}MB Tx={}MB ').format(dev, round(info['rx'],2), round(info['tx'],2)))
        else:
            result.append(_('Network: Unknown'))
        if options.use_ssl or options.use_own_ssl:
            result.append(_('IP address') + (': https://{}:{}').format(helpers.get_ip(), options.web_port))
        else:
            result.append(_('IP address') + (': http://{}:{}').format(helpers.get_ip(), options.web_port))
        result.append(_('Uptime') + ': {}'.format(helpers.uptime()))
        result.append(_('CPU temp') + ': {} {}'.format(helpers.get_cpu_temp(options.temp_unit), options.temp_unit))
        result.append(_('CPU usage') + ': {} %'.format(helpers.get_cpu_usage()))
        result.append(_('CPU serial number') + ': {}'.format(helpers.cpu_info()))
        result.append(_('MAC adress') + ': {}'.format(helpers.get_mac()))
        try:
            result.append(_('Wi-Fi signal') + ': {} %'.format(helpers.read_wifi_signal()))
        except:
            pass    
        result.append(_('I2C HEX Adress') + ': ')
        i2c_addresses = set()
        try:
            i2c_addresses = scan_i2c_addresses()
            result.append(format_i2c_addresses(i2c_addresses))
        except Exception:
            result.append(_('Could not open any i2c device!'))

        # I2C test for Air Temperature and Humidity Monitor plugin
        if 0x03 in i2c_addresses:
            result.append(_('Found ATMEGA328 for Air Temperature and Humidity Monitor plugin (0x03).'))

        # I2C test for Water Tank Monitor plugin
        if 0x04 in i2c_addresses:
            result.append(_('Found ATMEGA328 for Water Tank Monitor plugin (0x04).'))

        # I2C test for Humidity Monitor plugin
        if 0x05 in i2c_addresses:
            result.append(_('Found ATMEGA328 for Humidity Monitor plugin (0x05).'))

        # I2C test for Button Control plugin
        if 0x27 in i2c_addresses:
            result.append(_('Found MCP23017 for Button Control plugin (0x27).'))

        # I2C test for LCD Display plugin
        search_range = {addr: 'PCF8574' for addr in range(32, 40)}
        search_range.update({addr: 'PCF8574A' for addr in range(56, 63)})    
        if any(addr in i2c_addresses for addr in search_range):
            if 0x27 in i2c_addresses:
                result.append(_('Warning: MCP23017 found for Button Control plugin (0x27). The address for PCF8574 must be different, not 0x27! If it is the same, change it on the LCD display board.'))
            result.append(_('Found PCF8574 for LCD Display plugin (0x20-0x28, 0x38-0x3F).'))

        # I2C test for Wind Speed Monitor/ Water Meter meter plugin
        search_range = {addr: 'PCF8583' for addr in range(80, 81)}
        if any(addr in i2c_addresses for addr in search_range):
            result.append(_('Found PCF8583 for Wind Speed Monitor or Water Meter plugin (0x50-0x51).'))

        # I2C test for Real Time and NTP time plugin
        if 0x68 in i2c_addresses:
            result.append(_('Found DS1307 for Real Time and NTP time plugin (0x68).'))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result


def get_usb():
    """Returns the usb data."""
    result = []
    try:
        cmd = 'lsusb'
        if (cmd.find('Error') != -1):
            result.append(_('Could not open lsusb!'))
        else:    
            result.append(process(cmd))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result


def get_tty():
    """Returns the tty data."""
    result = []
    try:
        result.append('\n'.join(sorted(glob.glob('/dev/tty*'))))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result

def get_aux():
    """Returns the from aux output."""
    result = []
    try:
        cmd = 'ps aux'
        if (cmd.find('Error') != -1):
            result.append(_('Could not open ps aux!'))
        else:    
            result.append(process(cmd))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result

def get_part():
    """Returns the from partitions."""
    result = []
    try:
        cmd = 'cat /proc/partitions'
        if (cmd.find('Error') != -1):
            result.append(_('Could not open cat /proc/partitions!'))
        else:    
            result.append(process(cmd))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result

def get_cpu():
    """Returns the CPU info."""
    result = []
    try:
        cmd = 'cat /proc/cpuinfo'
        if (cmd.find('Error') != -1):
            result.append(_('Could not open cat /proc/cpuinfo!'))
        else:    
            result.append(process(cmd))

    except Exception:
        log.error(NAME, traceback.format_exc())
        pass

    return result    


def find_address(search_range, range=False):
    try:
        import smbus
        bus = smbus.SMBus(0 if helpers.get_rpi_revision() == 1 else 1)
        if range:
           for addr, type in search_range.items():
               try:
                   with system_info_i2c_transaction():
                       bus.read_byte(addr) 
                   return True
                   break
               except Exception:
                   pass
               else:
                   return False
        else:
           try:
               with system_info_i2c_transaction():
                   bus.read_byte(search_range) 
               return True
           except Exception:
               pass
           else:
               return False

    except ImportError:
        log.warning(NAME, _('Could not import smbus.'))
    finally:
        try:
            bus.close()
        except Exception:
            pass


def system_info_i2c_transaction():
    try:
        return i2c_transaction(timeout=I2C_SCAN_TIMEOUT, settle_time=I2C_SCAN_SETTLE_TIME, priority='low')
    except TypeError:
        return i2c_transaction(timeout=I2C_SCAN_TIMEOUT, settle_time=I2C_SCAN_SETTLE_TIME)


def scan_i2c_addresses():
    addresses = set()
    import smbus
    bus = smbus.SMBus(0 if helpers.get_rpi_revision() == 1 else 1)
    try:
        for addr in range(128):
            try:
                with system_info_i2c_transaction():
                    bus.read_byte(addr)
                addresses.add(addr)
            except Exception:
                pass
    finally:
        try:
            bus.close()
        except Exception:
            pass
    return addresses


def format_i2c_addresses(addresses):
    find_adr = _('Available addresses') + '\n'
    for addr in sorted(addresses):
        find_adr += '0x{:02x}\n'.format(addr)
    return find_adr

def get_all_addr():
    try:
        return format_i2c_addresses(scan_i2c_addresses())

    except ImportError:
        log.warning(NAME, _('Could not import smbus.'))

    return ''


def process(cmd):
    """process in system"""
    proc = subprocess.run(
        shlex.split(cmd),
        stderr=subprocess.STDOUT,
        stdout=subprocess.PIPE,
        timeout=20)
    return proc.stdout.decode('utf-8')

################################################################################
# Web pages:                                                                   #
################################################################################
class status_page(ProtectedPage):
    """Load an html page"""

    def GET(self):
        qdict = web.input()
        find_usb = helpers.get_input(qdict, 'find_usb', False, lambda x: True)
        find_tty = helpers.get_input(qdict, 'find_tty', False, lambda x: True)
        aux = helpers.get_input(qdict, 'aux', False, lambda x: True) 
        part = helpers.get_input(qdict, 'part', False, lambda x: True)
        cpu = helpers.get_input(qdict, 'cpu', False, lambda x: True)

        if find_usb:
            verify_csrf(qdict)
            return self.plugin_render.system_info(get_usb())

        if find_tty:
            verify_csrf(qdict)
            return self.plugin_render.system_info(get_tty())

        if aux:
            return self.plugin_render.system_info(get_aux())

        if part:
            return self.plugin_render.system_info(get_part())

        if cpu:
            return self.plugin_render.system_info(get_cpu())

        return self.plugin_render.system_info(get_overview())

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = {}
    return snapshot('system_info', enabled=True, running=None, state=state,
                    data={'system': platform.system(), 'release': platform.release(), 'python': platform.python_version(), 'machine': platform.machine()}, measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='System name, release, machine architecture and Python version; no I2C scan or OS commands.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
