# -*- coding: utf-8 -*-
__author__ = u'Martin Pihrt'
# this plugins print statistics from web 

from threading import Thread, Event

import json
import hashlib
import time
import traceback
import urllib.request

import web
from ospy.webpages import ProtectedPage
from ospy.log import log
from plugins import plugin_url, get_runtime
from ospy.helpers import datetime_string, verify_csrf


NAME = 'Usage Statistics'
MENU =  _(u'Package: Usage Statistics')
LINK = 'status_page'
STATISTICS_URL = 'https://pihrt.com/ospystats/statistics.json'
REQUEST_TIMEOUT = 10
MAX_DOWNLOAD_BYTES = 1024 * 1024
REFRESH_INTERVAL = 3600
MANUAL_REFRESH_INTERVAL = 60
ERROR_LOG_THROTTLE = 300
runtime = get_runtime()


def _normalize_id(value):
    return str(value or '').strip().lower()


def _id_matches(record_id, local_id):
    """Accept legacy plain UUIDs and new SHA-256 anonymized identifiers."""
    record_id = _normalize_id(record_id)
    local_id = _normalize_id(local_id)
    if not record_id or not local_id:
        return False
    if record_id == local_id:
        return True
    return record_id == hashlib.sha256(local_id.encode('utf-8')).hexdigest()


class StatusChecker(Thread):
    def __init__(self):
        Thread.__init__(self)
        self.daemon = True
        self.started = Event()
        self._stop_event = runtime.stop_event

        self.status = {
            'pageOK': _(u'Error: data cannot be downloaded from') +  ' www.pihrt.com!',
            'pageID': ' ',
            'pageOKstate': False,
            'current_id': '',
            'records': [],
            'updated': ''
            }

        self._sleep_time = 0
        self._last_update = 0
        self._last_error_log = 0
        self.start()

    def stop(self):
        self._stop_event.set()

    def _sleep(self, secs):
        self._sleep_time = secs
        while self._sleep_time > 0 and not self._stop_event.is_set():
            time.sleep(1)
            self._sleep_time -= 1

    def update(self):
        self._sleep_time = 0

    def _log_problem(self, message):
        now = time.time()
        if now - self._last_error_log >= ERROR_LOG_THROTTLE:
            log.error(NAME, message)
            self._last_error_log = now

    def _download_statistics(self):
        request = urllib.request.Request(STATISTICS_URL, headers={'User-Agent': 'OSPy Usage Statistics'})
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            return response.read(MAX_DOWNLOAD_BYTES + 1)

    def update_statistics(self, force=False):
        """Refresh cached statistics data."""
        if not force and self._last_update and time.time() - self._last_update < MANUAL_REFRESH_INTERVAL:
            return

        try:
            body = self._download_statistics()
            if len(body) > MAX_DOWNLOAD_BYTES:
                raise ValueError(_('Downloaded statistics file is too large.'))

            json_data = json.loads(body.decode('utf-8'))
            users = json_data.get('user', [])
            if not isinstance(users, list):
                users = []

            records = []
            userID = ''
            userID_compare = ''
            self.status['pageID'] = ' '

            try:
                with open("./ospy/statistics/user_id", "r") as f:
                    userID = f.read().strip()
                userID_compare = _normalize_id(userID)
                self.status['pageID'] = _(u'Your ID is: ') + str(userID)
                self.status['current_id'] = userID
            except Exception:
                self.status['current_id'] = ''

            for user in users:
                if not isinstance(user, dict):
                    continue
                record_id = str(user.get('id', '')).strip()
                record_current = _id_matches(record_id, userID_compare)
                records.append({
                    'id': record_id,
                    'log': str(user.get('log', '')),
                    'ospy': str(user.get('ospy', '')),
                    'cpu': str(user.get('cpu', '')),
                    'distribution': str(user.get('distribution', '')),
                    'system': str(user.get('system', '')),
                    'python': str(user.get('python', '')),
                    'current': record_current,
                    'card_class': 'usage-card usage-card-current' if record_current else 'usage-card'
                })

            records.sort(key=lambda record: not record.get('current', False))
            self.status['pageOK'] =  _(u'The data from') +  ' www.pihrt.com ' +  _(u'was downloaded correctly.') + ' ' + datetime_string()
            self.status['pageOKstate'] = True
            self.status['records'] = records
            self.status['updated'] = datetime_string()
            self._last_update = time.time()
            log.clear(NAME)
            log.info(NAME, _('Usage statistics downloaded. Records: {}.').format(len(records)))

        except Exception:
            self.status['pageOK'] = _(u'Error: data cannot be downloaded from') +  ' www.pihrt.com!'
            self.status['pageOKstate'] = False
            self.status['current_id'] = ''
            self.status['records'] = []
            self._last_update = time.time()
            self._log_problem(_('Usage statistics plug-in') + ':\n' + traceback.format_exc())


    def run(self):
        self.started.set()
        while not self._stop_event.is_set():
            self.update_statistics(force=True)
            self._sleep(REFRESH_INTERVAL)

checker = None

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global checker
    if checker is None:
        checker = StatusChecker()
        runtime.register_thread(checker)


def stop():
    global checker
    worker = checker
    if worker is not None:
        worker.stop()
        worker.join(5)
        if checker is worker and not worker.is_alive():
            checker = None


def get_checker():
    global checker
    if checker is None:
        checker = StatusChecker()
        runtime.register_thread(checker)
    checker.started.wait(2)
    return checker


def health():
    """Return worker and public statistics download state."""
    worker_alive = checker is not None and checker.is_alive()
    status = checker.status if checker is not None else {}
    details = {
        _('Worker thread'): _('Running') if worker_alive else _('Stopped'),
        _('Statistics URL'): STATISTICS_URL,
        _('Records'): len(status.get('records', [])),
        _('Last update'): status.get('updated') or _('Not available'),
    }
    if not worker_alive:
        return {
            'status': 'error',
            'summary': _('Usage statistics worker is stopped.'),
            'details': details,
        }
    if not status.get('pageOKstate'):
        return {
            'status': 'warning',
            'summary': _('Usage statistics data is not available.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Usage statistics data is available.'),
        'details': details,
    }


def mobile_status():
    result = health()
    return {'status': result.get('status', 'unknown'),
            'title': _('Usage Statistics'),
            'summary': result.get('summary', ''),
            'updated': datetime_string()}


def mobile_cards(**_kwargs):
    result = health()
    metrics = [
        {'id': 'usage_{}'.format(index), 'label': label,
         'value': value, 'unit': ''}
        for index, (label, value) in enumerate(result.get('details', {}).items())
        if label != _('Statistics URL')
    ]
    return [{'id': 'usage_status', 'kind': 'metrics',
             'title': _('Usage statistics'), 'metrics': metrics}]

################################################################################
# Web pages:                                                                   #
################################################################################
class status_page(ProtectedPage):
    """Load an html statistics data."""

    def GET(self):
        status_checker = get_checker()
        status_checker.update_statistics()
        return self.plugin_render.usage_statistics(status_checker.status, log.events(NAME))

    def POST(self):
        qdict = web.input()
        verify_csrf(qdict)
        get_checker().update_statistics(force=True)

        raise web.seeother(plugin_url(status_page), True)

def mcp_status():
    """Explicit cached read adapter; does not poll hardware or change settings."""
    from plugins.mcp_server.readonly import (
        alive, cached_sources, select, snapshot, state_copy, worker_values)
    state = {}
    return snapshot('usage_statistics', enabled=True, running=alive(checker), state=state,
                    data=dict(worker_values(checker, ('updated', 'pageOKstate')), record_count=len(checker.status.get('records', [])) if checker is not None else 0), measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Last public-statistics download state, timestamp and record count; no installation identifiers or network request.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
