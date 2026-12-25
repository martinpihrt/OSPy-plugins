# -*- coding: utf-8 -*-

__author__ = 'Martin Pihrt' # www.pihrt.com

import json
import time
import datetime

import sys
import traceback
import os

from threading import Thread, Lock

import web
import smbus

from ospy import helpers
from ospy.options import options, rain_blocks
from ospy.log import log, logEM
from plugins import PluginOptions, plugin_url, plugin_data_dir, get_runtime
from ospy.helpers import get_rpi_revision
from ospy.webpages import ProtectedPage
from ospy.helpers import datetime_string, verify_csrf
from ospy.i2c_guard import i2c_transaction

from ospy.stations import stations
from ospy.scheduler import predicted_schedule, combined_schedule
from blinker import signal

from ospy.webpages import pluginScripts # Inject javascript to call our API for data and modify the display (in base.html)
from ospy.webpages import showInFooter # Enable plugin to display readings in UI footer

NAME = 'Current Loop Tanks Monitor'
MENU =  _('Package: Current Loop Tanks Monitor')
LINK = 'settings_page'

plugin_options = PluginOptions(
    NAME,
    {   # tanks 
        'label1':  _('Tank 1'),                  # label for tank 1 - 4
        'label2':  _('Tank 2'),
        'label3':  _('Tank 3'),
        'label4':  _('Tank 4'),
        'en_tank1': True,                        # enabling or disabling tank 1 - 4
        'en_tank2':False,
        'en_tank3': False,
        'en_tank4': False,
        'maxHeightCm1': 400,                     # maximal water height for measuring tank 1 - 4 (in cm)
        'maxHeightCm2': 400,
        'maxHeightCm3': 400,
        'maxHeightCm4': 400,
        'maxVolume1': 3000,                      # max volume in the tank 1 - 4 (in liters)
        'maxVolume2': 3000,
        'maxVolume3': 3000,
        'maxVolume4': 3000,
        'minVolt1': 0.0,                         # AIN0 min input value for 4mA
        'minVolt2': 0.0,                         # AIN0 min input value
        'minVolt3': 0.0,                         # AIN0 min input value
        'minVolt4': 0.0,                         # AIN0 min input value
        'maxVolt1': 4.096,                       # AIN0 max input value for 20mA
        'maxVolt2': 4.096,                       # AIN1 max input value
        'maxVolt3': 4.096,                       # AIN2 max input value
        'maxVolt4': 4.096,                       # AIN3 max input value
        'i2c': 0,                                # I2C for ADC converter ADS1115 (0x48 default)
        'measurement_interval': 5,               # interval for tank measuring in seconds
        'use_footer': True,                      # msg on footer on homepage
        'use_script': True,                      # enable script injection on homepage
        # logs
        'en_sql_log': False,                     # logging to sql database
        'en_log': False,                         # logging to local json file
        'type_log': 0,                           # 0 = show log and graph from local log file, 1 = from database
        'log_interval': 1,                       # interval for log in minutes
        'log_records': 0,                        # the number of records (0 = unlimited)
        'dt_from' : '2025-01-01T00:00',          # for graph history (from date time ex: 2024-02-01T6:00)
        'dt_to' : '2050-01-01T00:00',            # for graph history (to date time ex: 2024-03-17T12:00)
        # e-mail notifications
        'en_eml_tank1_low': False,               # send e-mail if water in tank 1 is LOW
        'en_eml_tank2_low': False,               # send e-mail if water in tank 2 is LOW
        'en_eml_tank3_low': False,               # send e-mail if water in tank 3 is LOW
        'en_eml_tank4_low': False,               # send e-mail if water in tank 4 is LOW
        'eml_tank1_low_lvl': 20,                 # min level in % tank 1 for threshold and send e-mail
        'eml_tank2_low_lvl': 20,                 # min level in % tank 2 for threshold and send e-mail
        'eml_tank3_low_lvl': 20,                 # min level in % tank 3 for threshold and send e-mail
        'eml_tank4_low_lvl': 20,                 # min level in % tank 4 for threshold and send e-mail
        'eml_tank1_high_lvl': 40,                # level in % tank 1 for release threshold and send e-mail
        'eml_tank2_high_lvl': 40,                # level in % tank 2 for release threshold and send e-mail
        'eml_tank3_high_lvl': 40,                # level in % tank 3 for release threshold and send e-mail
        'eml_tank4_high_lvl': 40,                # level in % tank 4 for release threshold and send e-mail
        'eml_subject_1': _('Report from OSPy: Tank 1 has minimal level!'),
        'eml_subject_2': _('Report from OSPy: Tank 2 has minimal level!'),
        'eml_subject_3': _('Report from OSPy: Tank 3 has minimal level!'),
        'eml_subject_4': _('Report from OSPy: Tank 4 has minimal level!'),
        # events - Regulate maximum water level
        ## tank 1
        'en_reg_tank1': False,                   # use maximal water regulation
        'reg_max_tank1': 300,                    # maximal water level in cm for activate
        'reg_mm_tank1': 60,                      # minutes for maximal runtime
        'reg_ss_tank1': 0,                       # seconds for maximal runtime
        'reg_min_tank1': 280,                    # minimal water level in cm for deactivate
        'reg_out_tank1': 0,                      # selector for output
        ## tank 2
        'en_reg_tank2': False,                   # use maximal water regulation
        'reg_max_tank2': 300,                    # maximal water level in cm for activate
        'reg_mm_tank2': 60,                      # minutes for maximal runtime
        'reg_ss_tank2': 0,                       # seconds for maximal runtime
        'reg_min_tank2': 280,                    # minimal water level in cm for deactivate
        'reg_out_tank2': 0,                      # selector for output
        ## tank 3
        'en_reg_tank3': False,                   # use maximal water regulation
        'reg_max_tank3': 300,                    # maximal water level in cm for activate
        'reg_mm_tank3': 60,                      # minutes for maximal runtime
        'reg_ss_tank3': 0,                       # seconds for maximal runtime
        'reg_min_tank3': 280,                    # minimal water level in cm for deactivate
        'reg_out_tank3': 0,                      # selector for output
        ## tank 4
        'en_reg_tank4': False,                   # use maximal water regulation
        'reg_max_tank4': 300,                    # maximal water level in cm for activate
        'reg_mm_tank4': 60,                      # minutes for maximal runtime
        'reg_ss_tank4': 0,                       # seconds for maximal runtime
        'reg_min_tank4': 280,                    # minimal water level in cm for deactivate
        'reg_out_tank4': 0,                      # selector for output
        # events - Regulate minimum water level
        ## tank 1
        'mini_en_reg_tank1': False,              # use minimal water regulation
        'mini_reg_max_tank1': 300,               # maximal water level in cm for deactivate
        'mini_reg_mm_tank1': 60,                 # minutes for maximal runtime
        'mini_reg_ss_tank1': 0,                  # seconds for maximal runtime
        'mini_reg_min_tank1': 280,               # minimal water level in cm for activate
        'mini_reg_out_tank1': 0,                 # selector for output
        ## tank 2
        'mini_en_reg_tank2': False,              # use maximal water regulation
        'mini_reg_max_tank2': 300,               # maximal water level in cm for deactivate
        'mini_reg_mm_tank2': 60,                 # minutes for maximal runtime
        'mini_reg_ss_tank2': 0,                  # seconds for maximal runtime
        'mini_reg_min_tank2': 280,               # minimal water level in cm for activate
        'mini_reg_out_tank2': 0,                 # selector for output
        ## tank 3
        'mini_en_reg_tank3': False,              # use maximal water regulation
        'mini_reg_max_tank3': 300,               # maximal water level in cm for deactivate
        'mini_reg_mm_tank3': 60,                 # minutes for maximal runtime
        'mini_reg_ss_tank3': 0,                  # seconds for maximal runtime
        'mini_reg_min_tank3': 280,               # minimal water level in cm for activate
        'mini_reg_out_tank3': 0,                 # selector for output
        ## tank 4
        'mini_en_reg_tank4': False,              # use maximal water regulation
        'mini_reg_max_tank4': 300,               # maximal water level in cm for deactivate
        'mini_reg_mm_tank4': 60,                 # minutes for maximal runtime
        'mini_reg_ss_tank4': 0,                  # seconds for maximal runtime
        'mini_reg_min_tank4': 280,               # minimal water level in cm for activate
        'mini_reg_out_tank4': 0,                 # selector for output
        # events - Stoping stations
        ## tank 1
        'en_stop_tank1': False,                  # use stoping stations if is minimum water level in the tank
        'delay_duration_tank1': 0,               # if there is no water in the tank and the stations stop, then we set the rain delay for this time for blocking
        'water_block_tank1': 5,                  # blocking for watering (add rain delay)
        'water_unblock_tank1': 10,               # unblocking for watering (cut rain delay)
        'used_stations_tank1': [0],              # use this station for stoping scheduler if station is activated in scheduler
        ## tank 2
        'en_stop_tank2': False,                  # use stoping stations if is minimum water level in the tank
        'delay_duration_tank2': 0,               # if there is no water in the tank and the stations stop, then we set the rain delay for this time for blocking
        'water_block_tank2': 5,                  # blocking for watering (add rain delay)
        'water_unblock_tank2': 10,               # unblocking for watering (cut rain delay)
        'used_stations_tank2': [0],              # use this station for stoping scheduler if station is activated in scheduler
        ## tank 3
        'en_stop_tank3': False,                  # use stoping stations if is minimum water level in the tank
        'delay_duration_tank3': 0,               # if there is no water in the tank and the stations stop, then we set the rain delay for this time for blocking
        'water_block_tank3': 5,                  # blocking for watering (add rain delay)
        'water_unblock_tank3': 10,               # unblocking for watering (cut rain delay)
        'used_stations_tank3': [0],              # use this station for stoping scheduler if station is activated in scheduler
        ## tank 4
        'en_stop_tank4': False,                  # use stoping stations if is minimum water level in the tank
        'delay_duration_tank4': 0,               # if there is no water in the tank and the stations stop, then we set the rain delay for this time for blocking
        'water_block_tank4': 5,                  # blocking for watering (add rain delay)
        'water_unblock_tank4': 10,               # unblocking for watering (cut rain delay)
        'used_stations_tank4': [0],              # use this station for stoping scheduler if station is activated in scheduler
    }
)

# Registers and cmd for ADS1115
ADS1115_CONVERSION_REG = 0x00
ADS1115_CONFIG_REG = 0x01

# Mode setting for independent channels (single-ended) AIN0 to AIN3
CONFIG_GAIN = 0x0200  # Gain 1 (range ±4.096V)
CONFIG_MODE = 0x0100  # Mode: single-shot

tanks = {}
tanks['levelCm']        = [0, 0, 0, 0]
tanks['volumeLiter']    = [0, 0, 0, 0]
tanks['levelPercent']   = [0, 0, 0, 0]
tanks['voltage']        = [0, 0, 0, 0]
tanks['label']          = [plugin_options['label1'], plugin_options['label2'], plugin_options['label3'], plugin_options['label4']]
tanks['use']            = [plugin_options['en_tank1'], plugin_options['en_tank2'], plugin_options['en_tank3'], plugin_options['en_tank4']]
tanks['io_error']       = False
tanks['channel_error']  = [False, False, False, False]
status_cache = {'message': None, 'time': 0}
runtime = get_runtime()
health_lock = Lock()
health_state = {
    'last_success': 0,
    'last_error': 0,
    'last_error_message': '',
}

if plugin_options['use_script']:
    script_path = "current_loop_tanks_monitor/script/tank.js"
    if script_path not in pluginScripts:
        pluginScripts.append(script_path)

################################################################################
# Main function loop:                                                          #
################################################################################

class Sender(Thread):
    global tanks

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
        tanks['label']   = [plugin_options['label1'], plugin_options['label2'], plugin_options['label3'], plugin_options['label4']]

    def _sleep(self, secs):
        self._sleep_time = secs
        while self._sleep_time > 0 and not self._stop_event.is_set():
            time.sleep(1)
            self._sleep_time -= 1

    def run(self):
        tank_mon = None
        last_millis = int(round(time.time() * 1000))                            # timer for saving log
        last_millis_2 = int(round(time.time() * 1000))                          # timer for periodic measuring
        send_eml = [0,0,0,0]                                                    # status for sending e-mails from tank 1-4
        eml_refresh = [1,1,1,1]                                                 # status for release sending e-mails from tank 1-4
        first_wait = True                                                       # waiting on first measure (blocking send email after power on)
        
        mini = [1,1,1,1]                                                        # regulation rain delay (auxiliary data type)
        mini2 = [1,1,1,1]                                                       # regulation maximal water in tank (auxiliary data type)
        mini3 = [1,1,1,1]                                                       # regulation maximal water in tank (auxiliary data type)
        mini4 = [1,1,1,1]                                                       # regulation minimal water in tank (auxiliary data type)
        mini5 = [1,1,1,1]                                                       # regulation minimal water in tank (auxiliary data type)        
        end = datetime.datetime.now()
        regulation_text = [_('Regulation NONE.')*4]

        for i in range(4):
            NM = '{} T{}'.format(NAME, i+1)                                     # NAME is 'Current Loop Tanks Monitor' and i is number 0-3 (for tank probe 1-4)
            if NM in rain_blocks:                                               # ex: if exists 'Current Loop Tanks Monitor T1' in rain delay, deleting it
                log.debug(NAME, _('Deleting: {} in rain delay.').format(NM))
                del rain_blocks[NM]

        get_data()
        self._sleep(1)
        get_data()

        if plugin_options['use_footer']:
            tank_mon = showInFooter()                                           # instantiate class to enable data in footer
            tank_mon.button = "current_loop_tanks_monitor/settings"             # button redirect on footer
            tank_mon.label =  _('Tanks')                                        # label on footer

        while not self._stop_event.is_set():
            try:
                millis = int(round(time.time() * 1000))

                ### periodically measuring
                if (millis - last_millis_2) >= measurement_interval_ms():
                    last_millis_2 = millis
                    get_data()

                ### periodically logging (xx minute interval)
                if plugin_options['en_log'] or plugin_options['en_sql_log']:
                    interval = (plugin_options['log_interval'] * 60000)
                    if (millis - last_millis) >= interval:
                       last_millis = millis
                       update_log()

                for i in range(4):
                    ### REGULATION: the water level is higher than the set minimum unblock level and the water level is lower than the set minimum
                    if plugin_options['en_stop_tank{}'.format(i+1)]:
                        if tanks['levelCm'][i] > plugin_options['water_unblock_tank{}'.format(i+1)] and not mini[i]:
                            mini[i] = True
                            NM = '{} T{}'.format(NAME, i+1)                                                      # NAME is 'Current Loop Tanks Monitor' and i is number 0-3 (for tank probe 1-4)
                            if NM in rain_blocks:                                                                # if exists 'Current Loop Tanks Monitor T1' in rain delay, deleting it
                                log.debug(NAME, _('Deleting: {} in rain delay.').format(NM))
                                del rain_blocks[NM]

                        # the water level is lower than the set minimum
                        if tanks['levelCm'][i] <= plugin_options['water_block_tank{}'.format(i+1)] and mini[i]:
                            mini[i] = False
                            set_stations_in_scheduler_off()
                            log.info(NAME, datetime_string() + ' ' + _('ERROR: Water in Tank: {}').format(plugin_options['label{}'.format(i+1)]) + ' < ' + str(plugin_options['water_block_tank{}'.format(i+1)]) + ' ' + _('cm') + _('!'))
                            delaytime = plugin_options['delay_duration_tank{}'.format(i+1)]
                            if delaytime > 0:
                                NM = '{} T{}'.format(NAME, i+1)
                                if NM not in rain_blocks:
                                    rain_blocks[NM] = datetime.datetime.now() + datetime.timedelta(hours=float(delaytime))

                    ### REGULATION: maximum water level
                    if plugin_options['en_reg_tank{}'.format(i+1)]:
                        reg_station = stations.get(plugin_options['reg_out_tank{}'.format(i+1)])
                        if tanks['levelCm'][i] > plugin_options['reg_max_tank{}'.format(i+1)]:                 # if actual water level in tank > set maximum water level
                            if mini2[i]:
                                mini2[i] = False
                                mini3[i] = True
                                regulation_text[i] = datetime_string() + ' ' + _('Regulation maximum set ON.') + ' ' + ' (' + _('Output') + ' ' +  str(reg_station.index+1) + ').'
                                start = datetime.datetime.now()
                                sid = reg_station.index
                                end = datetime.datetime.now() + datetime.timedelta(seconds=plugin_options['reg_ss_tank{}'.format(i+1)], minutes=plugin_options['reg_mm_tank{}'.format(i+1)])
                                new_schedule = {
                                    'active': True,
                                    'program': -1,
                                    'station': sid,
                                    'program_name': plugin_options['label{}'.format(i+1)],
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

                        if tanks['levelCm'][i] < plugin_options['reg_min_tank{}'.format(i+1)]:                  # if actual level in tank < set minimum water level
                            if mini3[i]:                                                                        # blocking for once
                                mini2[i] = True
                                mini3[i] = False
                                regulation_text[i] = datetime_string() + ' ' + _('Regulation maximum set OFF.') + ' ' + ' (' + _('Output') + ' ' +  str(reg_station.index+1) + ').'
                                sid = reg_station.index
                                stations.deactivate(sid)
                                active = log.active_runs()
                                for interval in active:
                                    if interval['station'] == sid:
                                        log.finish_run(interval)

                        now = datetime.datetime.now()
                        if now > end:                                                                           # if program end in schedule release five_text to true in regulation for next scheduling
                            mini2[i] = True
                            mini3[i] = False
                            regulation_text[i] = _('Regulation maximum water waiting.')

                        log.info(NAME, regulation_text[i])

                    ### REGULATION: minimum water level
                    if plugin_options['mini_en_reg_tank{}'.format(i+1)]:
                        reg_station = stations.get(plugin_options['mini_reg_out_tank{}'.format(i+1)])
                        if tanks['levelCm'][i] > plugin_options['mini_reg_max_tank{}'.format(i+1)]:            # if actual water level in tank > set maximum water level (to deactivate)
                            if mini5[i]:                                                                        # blocking for once
                                mini4[i] = True
                                mini5[i] = False
                                regulation_text[i] = datetime_string() + ' ' + _('Regulation minimum set OFF.') + ' ' + ' (' + _('Output') + ' ' +  str(reg_station.index+1) + ').'
                                sid = reg_station.index
                                stations.deactivate(sid)
                                active = log.active_runs()
                                for interval in active:
                                    if interval['station'] == sid:
                                        log.finish_run(interval)

                        if tanks['levelCm'][i] < plugin_options['mini_reg_min_tank{}'.format(i+1)]:             # if actual level in tank < set minimum water level (to activate)
                            if mini4[i]:
                                mini4[i] = False
                                mini5[i] = True
                                regulation_text[i] = datetime_string() + ' ' + _('Regulation minimum set ON.') + ' ' + ' (' + _('Output') + ' ' +  str(reg_station.index+1) + ').'
                                start = datetime.datetime.now()
                                sid = reg_station.index
                                end = datetime.datetime.now() + datetime.timedelta(seconds=plugin_options['mini_reg_ss_tank{}'.format(i+1)], minutes=plugin_options['mini_reg_mm_tank{}'.format(i+1)])
                                new_schedule = {
                                    'active': True,
                                    'program': -1,
                                    'station': sid,
                                    'program_name': plugin_options['label{}'.format(i+1)],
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

                        now = datetime.datetime.now()
                        if now > end:                                                                           # if program end in schedule release five_text to true in regulation for next scheduling
                            mini4[i] = True
                            mini5[i] = False
                            regulation_text[i] = _('Regulation minimum water waiting.')

                        log.info(NAME, regulation_text[i])
                    
                    ### check water level is lower than the set minimum for e-mails
                    if plugin_options['en_eml_tank{}_low'.format(i+1)] and not send_eml[i] and eml_refresh[i]:  # is enabled sendig e-mail and refresh is true and not sending
                        if tanks['levelPercent'][i] <= plugin_options['eml_tank{}_low_lvl'.format(i+1)]:        # level in tank xx < eml_tankXX_low_lvl
                            send_eml[i] = True
                            eml_refresh[i] = False

                    ### check water level is higher than the set minimum and release for e-mails
                    if plugin_options['en_eml_tank{}_low'.format(i+1)] and not eml_refresh[i]:                  # is enabled sendig e-mail and not refresh
                        if tanks['levelPercent'][i] >= plugin_options['eml_tank{}_high_lvl'.format(i+1)]:       # level in tank xx > eml_tankXX_high_lvl for release
                            eml_refresh[i] = True

                    ### send e-mail
                    if send_eml[i] and not first_wait:
                        try:
                            try_mail = None
                            from plugins.email_notifications_ssl import try_mail
                            if try_mail is not None:
                                msg = '<b>' + _('Current Loop Tanks Monitor plug-in') + '</b> ' + '<br><p style="color:red;">' + _('System detected error: Water Tank has minimum Water Level') +  ': ' + str(plugin_options['eml_tank{}_low_lvl'.format(i+1)]) + _('%') + '.\n' + '</p>'
                                msglog = _('Current Loop Tanks Monitor plug-in') + ': ' + _('System detected error: Water Tank has minimum Water Level') +  ': {}'.format(plugin_options['eml_tank{}_low_lvl'.format(i+1)]) + _('%') + '. '  
                                try_mail(msg, msglog, attachment=None, subject=plugin_options['eml_subject_{}'.format(i+1)]) # try_mail(text, logtext, attachment=None, subject=None)
                        except Exception:
                            log.info(NAME, _('E-mail not send! The Email Notifications plug-in is not found in OSPy or not correctly setuped.'))
                            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())

                        send_eml[i] = False

                ### footer on homepage
                if plugin_options['use_footer']:
                    if tank_mon is not None:
                        tempText = ""
                        if plugin_options['en_tank1']: 
                            tempText += '[{} {} % {} l] '.format(tanks['label'][0], round(tanks['levelPercent'][0]), round(tanks['volumeLiter'][0]))
                            if plugin_options['en_reg_tank1']:
                                tempText += '{} '.format(regulation_text[0])
                        if plugin_options['en_tank2']: 
                            tempText += '[{} {} % {} l] '.format(tanks['label'][1], round(tanks['levelPercent'][1]), round(tanks['volumeLiter'][1]))
                            if plugin_options['en_reg_tank2']:
                                tempText += '{} '.format(regulation_text[1])
                        if plugin_options['en_tank3']: 
                            tempText += '[{} {} % {} l] '.format(tanks['label'][2], round(tanks['levelPercent'][2]), round(tanks['volumeLiter'][2]))
                            if plugin_options['en_reg_tank3']:
                                tempText += '{} '.format(regulation_text[2])
                        if plugin_options['en_tank4']: 
                            tempText += '[{} {} % {} l] '.format(tanks['label'][3], round(tanks['levelPercent'][3]), round(tanks['volumeLiter'][3]))
                            if plugin_options['en_reg_tank4']:
                                tempText += '{} '.format(regulation_text[3])
                        if not plugin_options['en_tank1'] and not plugin_options['en_tank2'] and not plugin_options['en_tank3'] and not plugin_options['en_tank4']:
                            tempText = _('The measurement of all tanks is switched off.')
                        tank_mon.val = tempText.encode('utf8').decode('utf8')

                self._sleep(1)
                first_wait = False

            except Exception:
                log.clear(NAME)
                log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
                self._sleep(60)

sender = None

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global sender
    if sender is None:
        sender = Sender()
        runtime.register_thread(sender)


def stop():
    global sender
    worker = sender
    if worker is not None:
        worker.stop()
        worker.join(15)
        if sender is worker and not worker.is_alive():
            sender = None


def stop_tank_regulation(tank_index=None):
    """Release regulation runs created for one tank or for every tank."""
    indexes = range(4) if tank_index is None else (int(tank_index),)
    stopped = 0
    for index in indexes:
        if not 0 <= index < 4:
            raise ValueError(_('Selected tank resource does not exist.'))
        label = str(plugin_options.get('label{}'.format(index + 1), '') or
                    tanks.get('label', [''] * 4)[index])
        station_ids = {
            int(plugin_options.get('reg_out_tank{}'.format(index + 1), 0)),
            int(plugin_options.get('mini_reg_out_tank{}'.format(index + 1), 0)),
        }
        matching = [
            interval for interval in list(log.active_runs())
            if interval.get('station') in station_ids and
            interval.get('program_name') == label
        ]
        for interval in matching:
            stations.deactivate(interval['station'])
            log.finish_run(interval)
            stopped += 1
    log.info(NAME, _('Tank regulation was stopped by a provider action.'))
    return stopped


def record_measurement_success():
    with health_lock:
        health_state['last_success'] = time.time()
        health_state['last_error_message'] = ''


def record_measurement_error(message):
    with health_lock:
        health_state['last_error'] = time.time()
        health_state['last_error_message'] = str(message).splitlines()[-1]


def health():
    """Return worker, configuration and ADS1115 measurement state."""
    with health_lock:
        state = dict(health_state)
    worker_alive = sender is not None and sender.is_alive()
    active_channels = [
        channel + 1 for channel in range(4) if tank_requires_measurement(channel)
    ]
    i2c_addresses = [0x48, 0x49, 0x4A, 0x4B]
    details = {
        _('Worker thread'): _('Running') if worker_alive else _('Stopped'),
        _('Enabled tanks'): ', '.join(str(channel) for channel in active_channels) or _('None'),
        _('I2C address'): '0x{:02x}'.format(i2c_addresses[int(plugin_options['i2c'])]),
        _('Last successful measurement'): (
            datetime_string(time.localtime(state['last_success']))
            if state['last_success'] else _('Not available')
        ),
    }
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not active_channels:
        return {
            'status': 'unknown',
            'summary': _('The measurement of all tanks is switched off.'),
            'details': details,
        }
    if not worker_alive:
        return {
            'status': 'error',
            'summary': _('Current Loop Tanks Monitor worker is stopped.'),
            'details': details,
        }
    if state['last_error'] > state['last_success']:
        return {
            'status': 'error',
            'summary': state['last_error_message'],
            'details': details,
        }
    if not state['last_success']:
        return {
            'status': 'warning',
            'summary': _('Waiting for the first tank measurement.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Tank measurements are available.'),
        'details': details,
    }


def _provider_timestamp(epoch):
    return (datetime.datetime.utcfromtimestamp(epoch).isoformat() + 'Z') if epoch else None


def provider_capabilities():
    """Describe cached current-loop tank measurements."""
    return {
        'contract': 'ospy.provider.v1',
        'provider_id': 'current_loop_tanks_monitor',
        'resource_types': ['tank'],
        'values': [
            {'id': 'level_cm', 'quantity': 'water_level', 'unit': 'cm', 'value_type': 'number'},
            {'id': 'fill_percent', 'quantity': 'fill_ratio', 'unit': '%', 'value_type': 'number'},
            {'id': 'volume_liters', 'quantity': 'volume', 'unit': 'L', 'value_type': 'number'},
            {'id': 'sensor_voltage', 'quantity': 'voltage', 'unit': 'V', 'value_type': 'number'},
        ],
        'events': [{'code': 'current_loop_tanks_monitor.measurement'}],
        'alerts': [
            {'code': 'current_loop_tanks_monitor.channel_error'},
            {'code': 'current_loop_tanks_monitor.low_level'},
        ],
        'actions': [
            {'id': 'stop_regulation', 'risk': 'safety', 'parameters': {}},
        ],
    }


def provider_snapshot():
    """Return all enabled tanks from cache without reading the ADS1115."""
    with health_lock:
        state = dict(health_state)
    current = {
        key: list(tanks[key]) if isinstance(tanks.get(key), list) else tanks.get(key)
        for key in ('levelCm', 'volumeLiter', 'levelPercent', 'voltage',
                    'label', 'use', 'channel_error')
    }
    observed_at = _provider_timestamp(state['last_success'])
    enabled = [index for index in range(4)
               if plugin_options.get('en_tank{}'.format(index + 1), False)]
    if not enabled:
        provider_status = 'disabled'
    elif sender is None or not sender.is_alive():
        provider_status = 'unavailable'
    elif state['last_error'] > state['last_success']:
        provider_status = 'error'
    elif not state['last_success']:
        provider_status = 'stale'
    else:
        provider_status = 'ok'
    resources = []
    all_alerts = []
    for index in enabled:
        resource_id = 'tank-{}'.format(index + 1)
        channel_error = bool(current['channel_error'][index])
        resource_status = 'error' if channel_error else provider_status
        alerts = []
        error_time = state['last_error'] or state['last_success']
        if channel_error and error_time:
            alerts.append({
                'id': '{}.channel-error'.format(resource_id),
                'code': 'current_loop_tanks_monitor.channel_error',
                'severity': 'error', 'state': 'active',
                'opened_at': _provider_timestamp(error_time),
                'context': {'resource_id': resource_id},
            })
        low_enabled = plugin_options.get('en_eml_tank{}_low'.format(index + 1), False)
        low_limit = float(plugin_options.get('eml_tank{}_low_lvl'.format(index + 1), 0))
        if low_enabled and float(current['levelPercent'][index]) <= low_limit and observed_at:
            alerts.append({
                'id': '{}.low-level'.format(resource_id),
                'code': 'current_loop_tanks_monitor.low_level',
                'severity': 'warning', 'state': 'active', 'opened_at': observed_at,
                'context': {'resource_id': resource_id, 'minimum_percent': low_limit},
            })
        values = [
            ('level_cm', 'water_level', current['levelCm'][index], 'cm', 'derived'),
            ('fill_percent', 'fill_ratio', current['levelPercent'][index], '%', 'derived'),
            ('volume_liters', 'volume', current['volumeLiter'][index], 'L', 'derived'),
            ('sensor_voltage', 'voltage', current['voltage'][index], 'V', 'measured'),
        ]
        resources.append({
            'id': resource_id, 'type': 'tank', 'status': resource_status,
            'values': [{
                'id': item[0], 'quantity': item[1],
                'value': float(item[2]) if observed_at else None,
                'unit': item[3], 'value_type': 'number', 'quality': item[4],
                'observed_at': observed_at,
            } for item in values],
            'alerts': alerts,
        })
        all_alerts.extend(alerts)
    return {
        'contract': 'ospy.provider.v1',
        'provider_id': 'current_loop_tanks_monitor',
        'status': provider_status, 'observed_at': observed_at,
        'resources': resources, 'events': [], 'alerts': all_alerts,
    }


def provider_execute_action(action_id, resource_id='', parameters=None):
    """Execute a declared Current Loop Tanks Monitor action."""
    parameters = {} if parameters is None else parameters
    if action_id != 'stop_regulation':
        raise ValueError(_('Unsupported Current Loop Tanks Monitor provider action.'))
    if not isinstance(parameters, dict) or parameters:
        raise ValueError(_('Stop regulation does not accept parameters.'))
    if resource_id:
        if not resource_id.startswith('tank-'):
            raise ValueError(_('Selected tank resource does not exist.'))
        try:
            tank_index = int(resource_id.split('-', 1)[1]) - 1
        except (TypeError, ValueError):
            raise ValueError(_('Selected tank resource does not exist.'))
        if not 0 <= tank_index < 4 or not plugin_options.get(
                'en_tank{}'.format(tank_index + 1), False):
            raise ValueError(_('Selected tank resource does not exist.'))
    else:
        tank_index = None
    stopped = stop_tank_regulation(tank_index)
    return {
        'status': 'ok',
        'message': _('Current Loop tank regulation was stopped.'),
        'data': {'stopped_runs': stopped},
    }


def _mobile_tank_series(from_time=None, to_time=None, max_points=400):
    from plugins.current_loop_tanks_monitor.mobile_history import mobile_history
    definitions = []
    for index in range(8):
        tank_index = index % 4
        if not plugin_options.get('en_tank{}'.format(tank_index + 1), False):
            definitions.append(None)
            continue
        definitions.append((
            'tank-{}-{}'.format(tank_index + 1,
                                'liters' if index >= 4 else 'percent'),
            tanks['label'][tank_index], 'l' if index >= 4 else '%'))
    source = 'sql' if plugin_options.get('type_log', 0) == 1 else 'local'
    graph_data = read_graph_sql_log() if source == 'sql' else read_graph_log()
    return mobile_history(graph_data, definitions, from_time, to_time,
                          max_points, source)


def mobile_status():
    result = health()
    return {
        'status': result.get('status', 'unknown'),
        'title': _('Current Loop Tanks Monitor'),
        'summary': result.get('summary', ''),
        'updated': (
            datetime_string(time.localtime(health_state['last_success']))
            if health_state['last_success'] else ''
        ),
    }


def mobile_cards(from_time=None, to_time=None, max_points=400):
    metrics = []
    for index in range(4):
        if not plugin_options['en_tank{}'.format(index + 1)]:
            continue
        metrics.extend([
            {'label': '{} - {}'.format(tanks['label'][index], _('Level')),
             'value': round(float(tanks['levelPercent'][index]), 1), 'unit': '%'},
            {'label': '{} - {}'.format(tanks['label'][index], _('Volume')),
             'value': round(float(tanks['volumeLiter'][index]), 1), 'unit': 'l'},
        ])
    series, history = _mobile_tank_series(from_time, to_time, max_points)
    return [{
        'id': 'tanks',
        'title': _('Tank levels'),
        'metrics': metrics,
        'series': series,
        'history': history,
    }]


def set_stations_in_scheduler_off():
    """Stoping selected station in scheduler."""
    
    current_time  = datetime.datetime.now()
    check_start = current_time - datetime.timedelta(days=1)
    check_end = current_time + datetime.timedelta(days=1)

    # In manual mode we cannot predict, we only know what is currently running and the history
    if options.manual_mode:
        active = log.finished_runs() + log.active_runs()
    else:
        active = combined_schedule(check_start, check_end)

    ending = False

    # active stations
    for entry in active:
        for i in range(4):
            if plugin_options['en_stop_tank{}'.format(i+1)]:
                for used_stations in plugin_options['used_stations_tank{}'.format(i+1)]:    # selected stations for stoping
                    if entry['station'] == used_stations:                                   # is this station in selected stations? 
                        log.finish_run(entry)                                               # save end in log 
                        stations.deactivate(entry['station'])                               # stations to OFF
                        ending = True
    if ending:
        log.info(NAME, _('Stoping stations in scheduler'))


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
            time.sleep(0.1)
        else:
            break

    if not tries:
        raise error

    return result


def measurement_interval_ms():
    return max(1, int(plugin_options.get('measurement_interval', 5))) * 1000


def tank_requires_measurement(channel):
    tank_no = channel + 1
    return (
        plugin_options.get('en_tank{}'.format(tank_no), False)
        or plugin_options.get('en_stop_tank{}'.format(tank_no), False)
        or plugin_options.get('en_reg_tank{}'.format(tank_no), False)
        or plugin_options.get('mini_en_reg_tank{}'.format(tank_no), False)
        or plugin_options.get('en_eml_tank{}_low'.format(tank_no), False)
    )


def write_status(message, force=False):
    now_time = time.time()
    if force or message != status_cache['message'] or now_time - status_cache['time'] >= 60:
        log.clear(NAME)
        log.info(NAME, message)
        status_cache['message'] = message
        status_cache['time'] = now_time


# Functions to read ADC on a specific channel
def read_adc(bus, channel):
    if channel == 0:
        config = 0x4000  # AIN0 single-ended
    elif channel == 1:
        config = 0x5000  # AIN1 single-ended
    elif channel == 2:
        config = 0x6000  # AIN2 single-ended
    elif channel == 3:
        config = 0x7000  # AIN3 single-ended
    else:
        raise ValueError(_('Error: Invalid channel.'))

    config |= CONFIG_GAIN | CONFIG_MODE | 0x8000  # Start single-conversion


    i2c_adr_list = [0x48, 0x49, 0x4A, 0x4B]
    i2c_adr = i2c_adr_list[plugin_options["i2c"]]

    # Write config to ADS1115
    try:
        with i2c_transaction():
            bus.write_i2c_block_data(i2c_adr, ADS1115_CONFIG_REG, [(config >> 8) & 0xFF, config & 0xFF])
    except IOError:
        raise IOError(_('Error: No I2C bus or ADC available on address 0x48, 0x49, 0x4A, 0x4B.'))

    # Waiting for the conversion to complete
    time.sleep(0.2)

    # Reading the result from the conversion register
    try:
        with i2c_transaction():
            result = bus.read_i2c_block_data(i2c_adr, ADS1115_CONVERSION_REG, 2)
    except IOError:
        raise IOError(_('Error: It is not possible to read data from the AD converter.'))

    raw_adc = (result[0] << 8) | result[1]

    # Convert to voltage range if the result exceeds 16bit
    if raw_adc > 0x7FFF:
        raw_adc -= 0x10000

    # Converting ADC value to voltage
    voltage = raw_adc * 4.096 / 32768.0  # ±4.096V range, 16bit convert

    return round(voltage if voltage > 0 else 0, 3)  # return positive voltage or 0


def get_data():
    global tanks

    tanks['use'] = [plugin_options['en_tank1'], plugin_options['en_tank2'], plugin_options['en_tank3'], plugin_options['en_tank4']]
    active_channels = [channel for channel in range(4) if tank_requires_measurement(channel)]
    if not active_channels:
        tanks['io_error'] = False
        tanks['channel_error'] = [False, False, False, False]
        write_status(_('The measurement of all tanks is switched off.'))
        return

    try:
        bus = smbus.SMBus(1 if get_rpi_revision() >= 2 else 0)
    except (FileNotFoundError, OSError) as error:
        tanks['io_error'] = True
        tanks['channel_error'] = [True, True, True, True]
        message = _('Error: the I2C bus is not available.')
        record_measurement_error(error or message)
        write_status(message)
        return
    
    # Definition for the tank level for each channel (minimum and maximum voltage)
    LEVEL_DEFINITIONS = {
        0: {"min": plugin_options['minVolt1'], "max": plugin_options['maxVolt1']},  # AIN0
        1: {"min": plugin_options['minVolt2'], "max": plugin_options['maxVolt2']},  # AIN1
        2: {"min": plugin_options['minVolt3'], "max": plugin_options['maxVolt3']},  # AIN2
        3: {"min": plugin_options['minVolt4'], "max": plugin_options['maxVolt4']}   # AIN3
    }

    MAX_DEFINITION = {
        0: {"max": plugin_options['maxHeightCm1'], "maxVol": plugin_options['maxVolume1']},
        1: {"max": plugin_options['maxHeightCm2'], "maxVol": plugin_options['maxVolume2']},
        2: {"max": plugin_options['maxHeightCm3'], "maxVol": plugin_options['maxVolume3']},
        3: {"max": plugin_options['maxHeightCm4'], "maxVol": plugin_options['maxVolume4']},
    }

    # Reading all four channels
    IO_error = False
    VAL_error = False
    adc_values = []
    channel_error = [False, False, False, False]

    for channel in active_channels:
        try:
            adc_value = try_io(lambda: read_adc(bus, channel))
            adc_values.append(adc_value)

            # Voltage conversion to tank level for the current channel
            min_voltage = LEVEL_DEFINITIONS[channel]["min"]
            max_voltage = LEVEL_DEFINITIONS[channel]["max"]

            level_percentage = voltage_to_level(adc_value, min_voltage, max_voltage)
            level_cm = level_to_cm(level_percentage, MAX_DEFINITION[channel]["max"])
            volume_liter = (level_cm / MAX_DEFINITION[channel]["max"]) * MAX_DEFINITION[channel]["maxVol"]

            tanks['voltage'][channel] = adc_value
            tanks['levelPercent'][channel] = level_percentage
            tanks['levelCm'][channel] = level_cm
            tanks['volumeLiter'][channel] = volume_liter
            tanks.setdefault('mcp_samples', [None] * 4)[channel] = dict(
                observed=time.time(), levelCm=level_cm, levelPercent=level_percentage,
                volumeLiter=volume_liter, voltage=adc_value)

        except ValueError as ve:
            VAL_error = True
            channel_error[channel] = True
            #log.error(NAME, _('Error for channel {}: {}.').format(channel, ve))

        except IOError as ioe:
            IO_error = True
            channel_error[channel] = True
            #log.error(NAME, _('I/O error for channel {}: {}.').format(channel, ioe))

    tanks['io_error'] = IO_error
    tanks['channel_error'] = channel_error

    if IO_error:    
        record_measurement_error(_('Error: I/O.'))
        write_status(_('Error: I/O.'))

    if VAL_error:
        record_measurement_error(_('Error: ADC value.'))
        write_status(_('Error: ADC value.'))

    if not IO_error and not VAL_error:
        record_measurement_success()
        write_status(_('No problems (measurement works as it should).'))

    close_bus = getattr(bus, 'close', None)
    if callable(close_bus):
        close_bus()


def scan_i2c():
    bus = None
    try:
        bus = smbus.SMBus(1)
    except FileNotFoundError:
       log.error(NAME, _('Error: I2C bus is not available.'))
       return []

    devices = []
    for address in range(128):
        try:
            with i2c_transaction():
                bus.write_byte(address, 0)
            devices.append(hex(address))
        except OSError:
            pass
    if devices:
        #log.info(NAME, _('I2C devices found at the following addresses: {}.').format(devices))
        return devices
    else:
        log.error(NAME, _('No I2C device was found.'))
        return []


def voltage_to_level(voltage, min_voltage, max_voltage):
    if voltage < min_voltage:
        return 0.0
    elif voltage > max_voltage:
        return 100.0
    else:
        return (voltage - min_voltage) / (max_voltage - min_voltage) * 100.0


def level_to_cm(level, maxHeightCm):
    # Makes sure the level is in the range 0-100
    level = max(0, min(level, 100))
    # Calculation of the level in centimeters from the percentage
    return (level / 100) * maxHeightCm


def write_graph_log(json_data):
    """Write data to graph json file."""
    try:
        with open(os.path.join(plugin_data_dir(), 'graph.json'), 'w') as outfile:
            json.dump(json_data, outfile)
    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass


def create_default_graph():
    """Create default graph json file."""

    graph_data = [
        {"station": '{} %'.format(plugin_options['label1']), "balances": {}},
        {"station": '{} %'.format(plugin_options['label2']), "balances": {}},
        {"station": '{} %'.format(plugin_options['label3']), "balances": {}},
        {"station": '{} %'.format(plugin_options['label4']), "balances": {}},
        {"station": '{} l'.format(plugin_options['label1']), "balances": {}},
        {"station": '{} l'.format(plugin_options['label2']), "balances": {}},
        {"station": '{} l'.format(plugin_options['label3']), "balances": {}},
        {"station": '{} l'.format(plugin_options['label4']), "balances": {}},
    ]
    write_graph_log(graph_data)
#    log.debug(NAME, _('Create default graph json file.'))


def write_log(json_data):
    """Write data to log json file."""
    try:
        with open(os.path.join(plugin_data_dir(), 'log.json'), 'w') as outfile:
            json.dump(json_data, outfile)
    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass


def read_graph_log():
    """Read graph data from json file."""
    data = []

    try:
        with open(os.path.join(plugin_data_dir(), 'graph.json')) as logf:
            data = json.load(logf)
    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass
    return data


def read_graph_sql_log():
    """Read graph data from database file and convert it to json balance file."""
    data = []

    try:
        sql_data = read_sql_log()
 
        graph_data = [
            {"station": '{} %'.format(plugin_options['label1']), "balances": {}},
            {"station": '{} %'.format(plugin_options['label2']), "balances": {}}, 
            {"station": '{} %'.format(plugin_options['label3']), "balances": {}},
            {"station": '{} %'.format(plugin_options['label4']), "balances": {}},
            {"station": '{} l'.format(plugin_options['label1']), "balances": {}},
            {"station": '{} l'.format(plugin_options['label2']), "balances": {}},
            {"station": '{} l'.format(plugin_options['label3']), "balances": {}},
            {"station": '{} l'.format(plugin_options['label4']), "balances": {}},                        
        ]

        if sql_data is not None:
            for row in sql_data:
                # row[0] is ID, row[1] is datetime, row[2] is tank 1, tank 2 ...
                epoch = int(datetime.datetime.timestamp(row[1]))

                tmp0 = graph_data[0]['balances']
                tank1 = {'total': float(row[2])}
                tmp0.update({epoch: tank1})

                tmp1 = graph_data[1]['balances']
                tank2 = {'total': float(row[3])}
                tmp1.update({epoch: tank2})

                tmp2 = graph_data[2]['balances']
                tank3 = {'total': float(row[4])}
                tmp2.update({epoch: tank3})

                tmp3 = graph_data[3]['balances']
                tank4 = {'total': float(row[5])}
                tmp3.update({epoch: tank4})

                tmp0 = graph_data[4]['balances']
                tank1 = {'total': float(row[6])}
                tmp0.update({epoch: tank1})

                tmp1 = graph_data[5]['balances']
                tank2 = {'total': float(row[7])}
                tmp1.update({epoch: tank2})

                tmp2 = graph_data[6]['balances']
                tank3 = {'total': float(row[8])}
                tmp2.update({epoch: tank3})

                tmp3 = graph_data[7]['balances']
                tank4 = {'total': float(row[9])}
                tmp3.update({epoch: tank4})

        data = graph_data

    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass
    return data


def read_log():
    """Read log data from json file."""
    data = []
    try:
        with open(os.path.join(plugin_data_dir(), 'log.json')) as logf:
            data = json.load(logf)
    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass
    return data


def read_sql_log():
    """Read log data from database file."""
    data = None

    try:
        from plugins.database_connector import execute_db
        sql = "SELECT * FROM `currentmonitor` ORDER BY id DESC"
        data = execute_db(sql, test=False, commit=False, fetch=True) # fetch=true return data from table in format: id,datetime,tank1,tank2,tank3,tank4
    except:
        log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
        pass
    return data


def update_log():
    """Update data in json files."""
    global tanks

    if plugin_options['en_log']:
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
        data['tank1'] = str(round(tanks['levelPercent'][0]))
        data['tank2'] = str(round(tanks['levelPercent'][1]))
        data['tank3'] = str(round(tanks['levelPercent'][2]))
        data['tank4'] = str(round(tanks['levelPercent'][3]))
        data['tank1vol'] = str(round(tanks['volumeLiter'][0]))
        data['tank2vol'] = str(round(tanks['volumeLiter'][1]))
        data['tank3vol'] = str(round(tanks['volumeLiter'][2]))
        data['tank4vol'] = str(round(tanks['volumeLiter'][3]))

        log_data.insert(0, data)
        if plugin_options['log_records'] > 0:
            log_data = log_data[:plugin_options['log_records']]

        try:
            write_log(log_data)
        except:
            write_log([])

        ### Data for graph log ###
        try:
            graph_data = read_graph_log()
        except:
            create_default_graph()
            graph_data = read_graph_log()
#            log.debug(NAME, _('Create default graph json file.'))

        timestamp = int(time.time())

        try:
            tmp0 = graph_data[0]['balances']
            tank1 = {'total': round(tanks['levelPercent'][0])} # percent tank 1
            tmp0.update({timestamp: tank1})

            tmp1 = graph_data[1]['balances']
            tank2 = {'total': round(tanks['levelPercent'][1])}
            tmp1.update({timestamp: tank2})

            tmp2 = graph_data[2]['balances']
            tank3 = {'total': round(tanks['levelPercent'][2])}
            tmp2.update({timestamp: tank3})

            tmp3 = graph_data[3]['balances']
            tank4 = {'total': round(tanks['levelPercent'][3])} # percent tank 4
            tmp3.update({timestamp: tank4})

            tmp0 = graph_data[4]['balances']
            tank1 = {'total': round(tanks['volumeLiter'][0])}  # volume tank 1
            tmp0.update({timestamp: tank1})

            tmp1 = graph_data[5]['balances']
            tank2 = {'total': round(tanks['volumeLiter'][1])}
            tmp1.update({timestamp: tank2})

            tmp2 = graph_data[6]['balances']
            tank3 = {'total': round(tanks['volumeLiter'][2])}
            tmp2.update({timestamp: tank3})

            tmp3 = graph_data[7]['balances']
            tank4 = {'total': round(tanks['volumeLiter'][3])}  # volume tank 4
            tmp3.update({timestamp: tank4})

            write_graph_log(graph_data)
#            log.info(NAME, _('Saving to graph log files.'))
        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
            create_default_graph()

    if plugin_options['en_sql_log']:
        try:
            from plugins.database_connector import execute_db, table_exists
            if not table_exists('currentmonitor'):
                sql = "CREATE TABLE IF NOT EXISTS `currentmonitor` (id INT NOT NULL AUTO_INCREMENT PRIMARY KEY, ts TIMESTAMP DEFAULT CURRENT_TIMESTAMP, tank1 VARCHAR(4), tank2 VARCHAR(4), tank3 VARCHAR(4), tank4 VARCHAR(4), tank1vol VARCHAR(4), tank2vol VARCHAR(4), tank3vol VARCHAR(4), tank4vol VARCHAR(4))"
                execute_db(sql, test=False, commit=False)
            # next insert data to table tankmonitor
            sql = "INSERT INTO `currentmonitor` (`tank1`, `tank2`, `tank3`, `tank4`, `tank1vol`, `tank2vol`, `tank3vol`, `tank4vol`) VALUES ('%s','%s','%s','%s','%s','%s','%s','%s')" % (round(tanks['levelPercent'][0]),round(tanks['levelPercent'][1]),round(tanks['levelPercent'][2]),round(tanks['levelPercent'][3]),round(tanks['volumeLiter'][0]),round(tanks['volumeLiter'][1]),round(tanks['volumeLiter'][2]),round(tanks['volumeLiter'][3]))
            execute_db(sql, test=False, commit=True)  # yes commit inserted data
#            log.debug(NAME, _('Saving to SQL database.'))
        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
            pass

################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for tank."""

    def GET(self):
        global sender
        i2c = None
        qdict = web.input()
        log_now = helpers.get_input(qdict, 'log_now', False, lambda x: True)
        find_i2c = helpers.get_input(qdict, 'find_i2c', False, lambda x: True)

        if sender is not None and log_now:
            verify_csrf(qdict)
            update_log()
            return self.plugin_render.current_loop_tanks_monitor(plugin_options, i2c)

        if sender is not None and find_i2c:
            verify_csrf(qdict)
            found = scan_i2c()
            i2c_adr_list = ['0x48', '0x49', '0x4A', '0x4B']
            matching_addresses = [address for address in found if address in i2c_adr_list]
            if matching_addresses:
                i2c = " ".join(matching_addresses)
            else:
                i2c = _('Not found at any known addresses: 0x48, 0x49, 0x4A, 0x4B')                
            return self.plugin_render.current_loop_tanks_monitor(plugin_options, i2c)

        # switch 1-4 on plugin homepage in tank (on-off for tanks)
        for i in range(1, 5):
            if sender is not None:
                if 'en_tank{}'.format(i) in qdict:
                    verify_csrf(qdict)
                    if qdict['en_tank{}'.format(i)] == 'on':
                        plugin_options.__setitem__('en_tank{}'.format(i), True)
                    if qdict['en_tank{}'.format(i)] == 'off':
                        plugin_options.__setitem__('en_tank{}'.format(i), False)

        return self.plugin_render.current_loop_tanks_monitor(plugin_options, i2c)

    def POST(self):
        verify_csrf()
        i2c = None
        return self.plugin_render.current_loop_tanks_monitor(plugin_options, i2c)


class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        return self.plugin_render.current_loop_tanks_monitor_help()


class graph_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        global sender
        qdict  = web.input()
        delfilter = helpers.get_input(qdict, 'delfilter', False, lambda x: True)
        qfilter = helpers.get_input(qdict, 'q', False, lambda x: True)

        if sender is not None and qfilter:                 # filter for graph 1 - 4 (if q=1 -> only graph 1...)
            q = qdict['q']
        else:
            q = 0                                          # any filter -> all graph 1-4
        
        if sender is not None and 'dt_from' in qdict and 'dt_to' in qdict:
            verify_csrf(qdict)
            dt_from = qdict['dt_from']
            dt_to = qdict['dt_to']
            plugin_options.__setitem__('dt_from', dt_from) #__setitem__(self, key, value)
            plugin_options.__setitem__('dt_to', dt_to)     #__setitem__(self, key, value)

        if sender is not None and delfilter:
            verify_csrf(qdict)
            from datetime import datetime, timedelta
            dt_now = (datetime.today() + timedelta(days=2)).date()
            plugin_options.__setitem__('dt_from', "2020-01-01T00:00")
            plugin_options.__setitem__('dt_to', "{}T00:00".format(dt_now))

        return self.plugin_render.current_loop_tanks_monitor_graph(plugin_options, q)


class graph_json(ProtectedPage):
    """Load an json data for graph"""

    def GET(self):
        global sender
        qdict  = web.input()
        qfilter = helpers.get_input(qdict, 'q', False, lambda x: True)
        if sender is not None and qfilter:                  # filter for graph 1 - 4 (if q=1 -> return json only graph 1...)
            q = int(qdict['q'])
        else:
            q = 0                                           # any filter -> return json all graph 1-4

        data = []
        try:
            from datetime import datetime

            dt_from_text = qdict.get('dt_from', plugin_options['dt_from'])
            dt_to_text = qdict.get('dt_to', plugin_options['dt_to'])

            dt_from = datetime.strptime(dt_from_text, '%Y-%m-%dT%H:%M') # from
            dt_to   = datetime.strptime(dt_to_text, '%Y-%m-%dT%H:%M')   # to

            epoch_time = datetime(1970, 1, 1)

            log_start = int((dt_from - epoch_time).total_seconds())
            log_end = int((dt_to - epoch_time).total_seconds())

            json_data = [{}]

            try:
                if plugin_options['type_log'] == 0:
                    json_data = read_graph_log()
                if plugin_options['type_log'] == 1:
                    json_data = read_graph_sql_log()
            except:
                log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
                pass

            if len(json_data) > 0:
                if q > 0:                                                              # filter for graph 1 - 4 (if q=1 -> return json only graph 1...)
                    temp_balances = {}
                    for key in json_data[q-1]['balances']:
                        try:
                            find_key = int(key.encode('utf8'))                         # key is in unicode ex: u'1601347000' -> find_key is int number
                        except:
                            find_key = key
                        if find_key >= log_start and find_key <= log_end:              # timestamp interval from <-> to
                            temp_balances[key] = json_data[q-1]['balances'][key]
                    data.append({ 'station': json_data[q-1]['station'], 'balances': temp_balances })
                else:  
                    for i in range(8):                                                 # 0=tank1 %, 1=tank2 %, 2=tank3 %, 3=tank4 %, 4=tank1 liter, 5=tank2 l, 6=tank3 l, 7=tank4 l
                        temp_balances = {}
                        for key in json_data[i]['balances']:
                            try:
                                find_key = int(key.encode('utf8'))                     # key is in unicode ex: u'1601347000' -> find_key is int number
                            except:
                                find_key = key
                            if find_key >= log_start and find_key <= log_end:          # timestamp interval from <-> to
                                temp_balances[key] = json_data[i]['balances'][key]
                        data.append({ 'station': json_data[i]['station'], 'balances': temp_balances })

        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
            pass

        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        return json.dumps(data)


class log_page(ProtectedPage):
    """Load an html page for log"""

    def GET(self):
        global sender
        qdict  = web.input()
        delSQL = helpers.get_input(qdict, 'delSQL', False, lambda x: True)
        delete = helpers.get_input(qdict, 'delete', False, lambda x: True)

        if sender is not None and delSQL:
            verify_csrf(qdict)
            try:
                from plugins.database_connector import execute_db
                sql = "DROP TABLE IF EXISTS `currentmonitor`"
                execute_db(sql, test=False, commit=False)  
                log.info(NAME, _('Deleting the currentmonitor table from the database.'))
            except:
                log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
                pass

        if sender is not None and delete:
            verify_csrf(qdict)
            write_log([])
            create_default_graph()
            raise web.seeother(plugin_url(log_page), True)

        return self.plugin_render.current_loop_tanks_monitor_log(read_log(), read_sql_log(), plugin_options)


class setup_page(ProtectedPage):
    """Load an html page for setup"""

    def GET(self):
        global sender
        qdict  = web.input()
        delSQL = helpers.get_input(qdict, 'delSQL', False, lambda x: True)

        for i in range(1, 5):
            param_name = f'del_rain_{i}'
            param_value = helpers.get_input(qdict, param_name, False, lambda x: True)
            if param_value:
                verify_csrf(qdict)
                NM = f'{NAME} T{i}'
                if NM in rain_blocks:
                    del rain_blocks[NM]
                    log.debug(NAME, datetime_string() + ': ' + _('Deleting: {} in rain delay.').format(NM))
                else:
                    log.debug(NAME, datetime_string() + ': ' + _('The button to remove the delay has been pressed, but no delay has been set before (no action used).'))

        if sender is not None and delSQL:
            verify_csrf(qdict)
            try:
                from plugins.database_connector import execute_db
                sql = "DROP TABLE IF EXISTS `currentmonitor`"
                execute_db(sql, test=False, commit=False)
                log.debug(NAME, _('Deleting the currentmonitor table from the database.'))
            except:
                log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
                pass

        return self.plugin_render.current_loop_tanks_monitor_setup(plugin_options, log.events(NAME)) 

    def POST(self):
        global sender

        qdict = web.input()
        verify_csrf(qdict)
        plugin_options.web_update(qdict)

        if sender is not None:
            sender.update()

        updateSignal = signal('hass_plugin_update')
        updateSignal.send()

        return self.plugin_render.current_loop_tanks_monitor_setup(plugin_options, log.events(NAME))


class data_json(ProtectedPage):
    """Returns tank data in JSON format."""
    global tanks

    def GET(self):
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-Type', 'application/json')
        data = {}

        try:
            data =  {
                'tank1': { 'use': plugin_options['en_tank1'], 'label': plugin_options['label1'], 'maxHeightCm': plugin_options['maxHeightCm1'], 'maxVolume':  plugin_options['maxVolume1'], 'level': round(tanks['levelCm'][0]), 'voltage': round(tanks['voltage'][0],3) },
                'tank2': { 'use': plugin_options['en_tank2'], 'label': plugin_options['label2'], 'maxHeightCm': plugin_options['maxHeightCm2'], 'maxVolume':  plugin_options['maxVolume2'], 'level': round(tanks['levelCm'][1]), 'voltage': round(tanks['voltage'][1],3) },
                'tank3': { 'use': plugin_options['en_tank3'], 'label': plugin_options['label3'], 'maxHeightCm': plugin_options['maxHeightCm3'], 'maxVolume':  plugin_options['maxVolume3'], 'level': round(tanks['levelCm'][2]), 'voltage': round(tanks['voltage'][2],3) },
                'tank4': { 'use': plugin_options['en_tank4'], 'label': plugin_options['label4'], 'maxHeightCm': plugin_options['maxHeightCm4'], 'maxVolume':  plugin_options['maxVolume4'], 'level': round(tanks['levelCm'][3]), 'voltage': round(tanks['voltage'][3],3) },
            }
        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())

        return json.dumps(data)


class log_csv(ProtectedPage):  # save log file from web as csv file type
    """Simple Log API"""
    def GET(self):
        data = []
        try:
            log_file = read_log()
            data  = "Date/Time"
            data += "; Date"
            data += "; Time"
            data += "; {} %".format(plugin_options['label1'])
            data += "; {} %".format(plugin_options['label2'])
            data += "; {} %".format(plugin_options['label3'])
            data += "; {} %".format(plugin_options['label4'])
            data += "; {} l".format(plugin_options['label1'])
            data += "; {} l".format(plugin_options['label2'])
            data += "; {} l".format(plugin_options['label3'])
            data += "; {} l".format(plugin_options['label4'])
            data += '\n'

            for interval in log_file:
                data += '; '.join([
                    interval['datetime'],
                    interval['date'],
                    interval['time'],
                    '{}'.format(interval['tank1']),
                    '{}'.format(interval['tank2']),
                    '{}'.format(interval['tank3']),
                    '{}'.format(interval['tank4']),
                    '{}'.format(interval['tank1vol']),
                    '{}'.format(interval['tank2vol']),
                    '{}'.format(interval['tank3vol']),
                    '{}'.format(interval['tank4vol']),
                ]) + '\n'

        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
            pass

        filestamp = time.strftime('%Y%m%d-%H%M%S')
        filename = 'local_log_{}_.csv'.format(filestamp)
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
            sql = "SELECT * FROM `currentmonitor`"
            log_file = execute_db(sql, test=False, commit=False, fetch=True) # fetch=true return data from table in format: id,datetime,tank1,2,3,4 in % and liter
            data  = "Id"
            data += "; Date/Time"
            data += "; {} %".format(plugin_options['label1'])
            data += "; {} %".format(plugin_options['label2'])
            data += "; {} %".format(plugin_options['label3'])
            data += "; {} %".format(plugin_options['label4'])
            data += "; {} l".format(plugin_options['label1'])
            data += "; {} l".format(plugin_options['label2'])
            data += "; {} l".format(plugin_options['label3'])
            data += "; {} l".format(plugin_options['label4'])
            data += '\n'

            for interval in log_file:
                data += '; '.join([
                    '{}'.format(interval[0]),
                    '{}'.format(interval[1]),
                    '{}'.format(interval[2]),
                    '{}'.format(interval[3]),
                    '{}'.format(interval[4]),
                    '{}'.format(interval[5]),
                    '{}'.format(interval[6]),
                    '{}'.format(interval[7]),
                    '{}'.format(interval[8]),
                    '{}'.format(interval[9]),
                ]) + '\n'

        except:
            log.error(NAME, _('Current Loop Tanks Monitor plug-in') + ':\n' + traceback.format_exc())
            pass

        filestamp = time.strftime('%Y%m%d-%H%M%S')
        filename = 'sql_log_{}_.csv'.format(filestamp)
        web.header('Access-Control-Allow-Origin', '*')
        web.header('Content-type', 'text/csv') # https://developer.mozilla.org/en-US/docs/Web/HTTP/Basics_of_HTTP/MIME_types/Common_types
        web.header('Content-Disposition', 'attachment; filename="{}"'.format(filename))
        return data

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = state_copy(health_state, ('last_success', 'last_error'), health_lock)
    return snapshot('current_loop_tanks_monitor', enabled=True, running=alive(sender), state=state,
                    data={'tanks': mcp_tank_values(state)}, measured=False, max_age=300,
                    units={'levelCm': 'cm', 'volumeLiter': 'L', 'levelPercent': '%', 'voltage': 'V'})


def mcp_register(register):
    register(name='status', description='All four tank levels, percentages, volumes, ADC voltages and channel errors.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')


def mcp_tank_values(state):
    from plugins.mcp_server.readonly import alive, snapshot
    result = []
    for index in range(4):
        failed = bool(tanks.get('channel_error', [False] * 4)[index])
        sample = tanks.get('mcp_samples', [None] * 4)[index] or {}
        current = snapshot('current_loop_tanks_monitor',
            enabled=bool(plugin_options.get('en_tank%d' % (index + 1))), running=alive(sender),
            state={'last_error': time.time() if failed else 0}, observed=sample.get('observed'),
            measured=True, max_age=max(30, float(plugin_options.get('measurement_interval', 5)) * 3),
            data={key: sample.get(key) for key in ('levelCm', 'volumeLiter', 'levelPercent', 'voltage')},
            units={'levelCm': 'cm', 'volumeLiter': 'L', 'levelPercent': '%', 'voltage': 'V'})
        current.update(id='tank-%d' % (index + 1), name=plugin_options.get('label%d' % (index + 1)), channel_error=failed)
        result.append(current)
    return result
