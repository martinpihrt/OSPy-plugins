# !/usr/bin/env python
# -*- coding: utf-8 -*-

__author__ = 'Martin Pihrt'

import web
import json
import traceback
import time
import html
import subprocess
import os
import mimetypes
import shlex
import sqlite3

from threading import Event, Lock, Thread

from plugins import PluginOptions, plugin_url, plugin_data_dir
from ospy.log import log
from ospy.helpers import datetime_string, get_input, verify_csrf
from ospy.webpages import ProtectedPage


################################################################################
# Plugin name, translated name, link for web page in init, plugin options      #
################################################################################
NAME = 'Database Connector'
MENU =  _('Package: Database Connector')
LINK = 'settings_page'
DB_CONNECT_TIMEOUT = 5
DB_ERROR_LOG_THROTTLE = 60
DB_COMMAND_LOG_THROTTLE = 60
DB_QUEUE_RETRY_INTERVAL = 10
QUEUE_FILENAME = 'database_queue.sqlite3'
MEBIBYTE = 1024 * 1024
DEFAULT_QUEUE_WARNING_MIB = 80
DEFAULT_QUEUE_MAX_MIB = 100
QUEUE_ENTRY_OVERHEAD_BYTES = 8192

plugin_options = PluginOptions(
    NAME,
    {
        'use': False,
        'use_buffer': False,
        'host': '192.168.88.248',
        'user': 'username',
        'pass': 'password',
        'port':  3306,
        'database': 'ospy',
        'sql_name': [],                # a list of all sql names in the plugin data directory
        'sql_size': [],                # sql size in bytes        
        'queue_size': 0,
        'queue_bytes': 0,
        'queue_warning_mib': DEFAULT_QUEUE_WARNING_MIB,
        'queue_max_mib': DEFAULT_QUEUE_MAX_MIB,
        'queue_email_alerts': False,
        'queue_email_subject': _('OSPy Database Connector queue alert'),
    }
)

is_installed_ok = False
_last_error_log = {'message': None, 'time': 0}
_last_command_log = 0
health_lock = Lock()
health_state = {
    'last_success': 0,
    'last_error': 0,
    'last_error_message': '',
    'connector_version': '',
}

################################################################################
# Main function loop:                                                          #
################################################################################
started = False
queue_thread = None
queue_stop_event = Event()
queue_db_lock = Lock()

################################################################################
# Helper functions:                                                            #
################################################################################
def start():
    global is_installed_ok, started, queue_thread
    started = True
    log.clear(NAME)
    if not plugin_options['use']:
        return
    try:
        import mysql.connector
        version = mysql.connector.__version_info__
        version_text = '.'.join(str(part) for part in version[:3])
        with health_lock:
            health_state['connector_version'] = version_text
            health_state['last_error_message'] = ''
        is_installed_ok = True
        log.info(NAME, _('Installed version mysql-connector-python:') + ' ' + version_text)
        if plugin_options['use_buffer']:
            start_queue_worker()
    except Exception as error:
        is_installed_ok = False
        record_db_error(error)
        log.info(NAME, _('Mysql-connector-python is not installed or any error.'))
        log.info(NAME, _('Error') + ':\n' + traceback.format_exc())


def stop():
    global started
    started = False
    queue_stop_event.set()
    if queue_thread is not None and queue_thread.is_alive():
        queue_thread.join(timeout=DB_CONNECT_TIMEOUT * 2 + 1)


def start_queue_worker():
    global queue_thread
    if not plugin_options['use'] or not plugin_options['use_buffer'] or not is_installed_ok:
        return
    init_db_queue()
    if queue_thread is None or not queue_thread.is_alive():
        queue_stop_event.clear()
        queue_thread = Thread(target=process_db_queue, name='database-connector-queue', daemon=True)
        queue_thread.start()


def record_db_success():
    with health_lock:
        health_state['last_success'] = time.time()
        health_state['last_error_message'] = ''


def record_db_error(message):
    with health_lock:
        health_state['last_error'] = time.time()
        health_state['last_error_message'] = str(message).splitlines()[-1]


def health():
    """Return connector dependency, configuration and last query state."""
    with health_lock:
        state = dict(health_state)
    details = {
        _('Lifecycle'): _('Started') if started else _('Stopped'),
        _('Host'): '{}:{}'.format(plugin_options['host'], plugin_options['port']),
        _('Database'): plugin_options['database'],
        _('Connector version'): state['connector_version'] or _('Not available'),
        _('Last successful database operation'): (
            datetime_string(time.localtime(state['last_success']))
            if state['last_success'] else _('Not available')
        ),
    }
    if plugin_options.get('use_buffer', False):
        queued_commands, queued_bytes = db_queue_status()
        details[_('Queued database commands')] = '{} ({:.2f} MiB)'.format(
            queued_commands, queued_bytes / float(MEBIBYTE))
    if state['last_error_message']:
        details[_('Last error')] = state['last_error_message']
    if not plugin_options['use']:
        return {
            'status': 'unknown',
            'summary': _('Database Connector is disabled.'),
            'details': details,
        }
    if not started:
        return {
            'status': 'error',
            'summary': _('Database Connector is stopped.'),
            'details': details,
        }
    if not is_installed_ok:
        return {
            'status': 'error',
            'summary': _('Mysql-connector-python is not installed or any error.'),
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
            'summary': _('Database connection has not been tested yet.'),
            'details': details,
        }
    return {
        'status': 'ok',
        'summary': _('Database connection is responding.'),
        'details': details,
    }


def install_db():
    cmd = "sudo pip install mysql-connector-python"
    log.info(NAME, _('Installing mysql connector python'))
    log.info(NAME, _('In error: externally-managed-environment use sudo rm /usr/lib/python3.11/EXTERNALLY-MANAGED and next install connector.') + '\n')
    log.info(NAME, _('If the installation is not successful, run the installation script to install the sql package "sudo bash ospy_setup.sh" in OSPy dir.') + '\n')
    run_command(cmd)


def run_command(cmd, return_text = None):
    try:
        args = shlex.split(cmd) if isinstance(cmd, str) else cmd
        proc = subprocess.run(args, stderr=subprocess.STDOUT, stdout=subprocess.PIPE, timeout=120)
        output = proc.stdout.decode('utf-8')
        if return_text is not None:
            return output
        else:
            log.info(NAME, output)

    except Exception:
        log.error(NAME, _('Database Connector plug-in') + ':\n' + traceback.format_exc())


def db_config():
    return {
      'user': plugin_options['user'],
      'password': plugin_options['pass'],
      'host': plugin_options['host'],
      'port': int(plugin_options['port']),
      'connection_timeout': DB_CONNECT_TIMEOUT,
      'raise_on_warnings': True
    }


def log_db_error(message):
    now = time.time()
    record_db_error(message)
    if message != _last_error_log['message'] or now - _last_error_log['time'] >= DB_ERROR_LOG_THROTTLE:
        _last_error_log['message'] = message
        _last_error_log['time'] = now
        log.error(NAME, message)


def should_log_command(test=False):
    global _last_command_log
    now = time.time()
    if test or now - _last_command_log >= DB_COMMAND_LOG_THROTTLE:
        _last_command_log = now
        return True
    return False


def is_idempotent_table_create(sql):
    normalized = ' '.join(str(sql).strip().upper().split())
    return normalized.startswith('CREATE TABLE IF NOT EXISTS ')


def queue_path():
    return os.path.join(plugin_data_dir(), QUEUE_FILENAME)


def _queue_limit_mib(name, default):
    return _positive_mib(plugin_options.get(name, default), default)


def _positive_mib(value, default):
    try:
        return max(1, min(1024, int(value)))
    except (TypeError, ValueError):
        return default


def queue_warning_bytes():
    return _queue_limit_mib('queue_warning_mib', DEFAULT_QUEUE_WARNING_MIB) * MEBIBYTE


def queue_max_bytes():
    warning_mib = _queue_limit_mib('queue_warning_mib', DEFAULT_QUEUE_WARNING_MIB)
    maximum_mib = _queue_limit_mib('queue_max_mib', DEFAULT_QUEUE_MAX_MIB)
    return max(warning_mib + 1, maximum_mib) * MEBIBYTE


def queue_limits_from_input(values):
    warning_mib = _positive_mib(
        values.get('queue_warning_mib', plugin_options.get('queue_warning_mib', DEFAULT_QUEUE_WARNING_MIB)),
        DEFAULT_QUEUE_WARNING_MIB,
    )
    maximum_mib = _positive_mib(
        values.get('queue_max_mib', plugin_options.get('queue_max_mib', DEFAULT_QUEUE_MAX_MIB)),
        DEFAULT_QUEUE_MAX_MIB,
    )
    if warning_mib >= maximum_mib:
        raise ValueError(_('The queue warning size must be lower than the maximum size.'))
    return warning_mib, maximum_mib


def _queue_used_bytes(connection):
    page_size = connection.execute('PRAGMA page_size').fetchone()[0]
    page_count = connection.execute('PRAGMA page_count').fetchone()[0]
    free_pages = connection.execute('PRAGMA freelist_count').fetchone()[0]
    return max(0, page_count - free_pages) * page_size


def _queue_metadata(connection, key):
    row = connection.execute(
        'SELECT value FROM queue_metadata WHERE key = ?', (key,)
    ).fetchone()
    return row[0] if row else ''


def _set_queue_metadata(connection, key, value):
    connection.execute(
        'INSERT OR REPLACE INTO queue_metadata (key, value) VALUES (?, ?)',
        (key, str(value)),
    )


def _queue_alert_due(connection, key, active):
    if not active:
        connection.execute('DELETE FROM queue_metadata WHERE key = ?', (key,))
        return False
    if _queue_metadata(connection, key):
        return False
    _set_queue_metadata(connection, key, '1')
    return True


def _refresh_queue_alert_state(connection, used_bytes):
    _queue_alert_due(connection, 'warning_alert_sent', used_bytes >= queue_warning_bytes())
    _queue_alert_due(connection, 'limit_alert_sent', used_bytes >= queue_max_bytes())


def init_db_queue():
    """Create the durable SQLite outbox used while the remote database is unavailable."""
    path = queue_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with queue_db_lock:
        connection = sqlite3.connect(path, timeout=10)
        try:
            connection.execute('CREATE TABLE IF NOT EXISTS pending_queries (id INTEGER PRIMARY KEY AUTOINCREMENT, sql TEXT NOT NULL, commit_after INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL)')
            connection.execute('CREATE TABLE IF NOT EXISTS queue_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
            connection.commit()
        finally:
            connection.close()


def db_queue_status():
    if not plugin_options['use_buffer']:
        return 0, 0
    try:
        init_db_queue()
        with queue_db_lock:
            connection = sqlite3.connect(queue_path(), timeout=10)
            try:
                count = connection.execute('SELECT COUNT(*) FROM pending_queries').fetchone()[0]
                return count, _queue_used_bytes(connection)
            finally:
                connection.close()
    except Exception as error:
        log_db_error(_('Unable to read database queue') + ': {}'.format(error))
        return 0, 0


def db_queue_size():
    return db_queue_status()[0]


def clear_db_queue():
    init_db_queue()
    with queue_db_lock:
        connection = sqlite3.connect(queue_path(), timeout=10)
        try:
            connection.execute('DELETE FROM pending_queries')
            _refresh_queue_alert_state(connection, 0)
            connection.commit()
        finally:
            connection.close()


def send_queue_email(kind, used_bytes):
    """Send one alert through the configured SSL notification plug-in."""
    if not plugin_options.get('queue_email_alerts', False):
        return False
    try:
        from plugins.email_notifications_ssl import try_mail
        used_mib = used_bytes / float(MEBIBYTE)
        maximum_mib = queue_max_bytes() / float(MEBIBYTE)
        if kind == 'limit':
            title = _('Database queue limit reached')
            text = _('New database commands are being rejected until queued commands are delivered or cleared.')
        else:
            title = _('Database queue is large')
            text = _('Database commands remain stored locally until the database becomes available.')
        subject = '{} - {}'.format(plugin_options.get('queue_email_subject', NAME), title)
        body_text = '{}: {:.1f} MiB / {:.0f} MiB. {}'.format(title, used_mib, maximum_mib, text)
        body_html = '<b>{}</b><p>{:.1f} MiB / {:.0f} MiB.</p><p>{}</p>'.format(
            html.escape(title), used_mib, maximum_mib, html.escape(text))
        return bool(try_mail(body_html, body_text, attachment=None, subject=subject))
    except Exception:
        log_db_error(_('Unable to send database queue alert') + ': ' + traceback.format_exc().splitlines()[-1])
        return False


def enqueue_db(sql, commit=False, created_at=None):
    init_db_queue()
    alert_kind = None
    used_bytes = 0
    result = None
    with queue_db_lock:
        connection = sqlite3.connect(queue_path(), timeout=10)
        try:
            sql_text = str(sql)
            used_bytes = _queue_used_bytes(connection)
            required_bytes = len(sql_text.encode('utf-8')) + QUEUE_ENTRY_OVERHEAD_BYTES
            if used_bytes + required_bytes > queue_max_bytes():
                if _queue_alert_due(connection, 'limit_alert_sent', True):
                    alert_kind = 'limit'
                log_db_error(_('Database queue limit reached; command was not queued.'))
            else:
                queued_at = time.time() if created_at is None else float(created_at)
                connection.execute('INSERT INTO pending_queries (sql, commit_after, created_at) VALUES (?, ?, ?)', (sql_text, int(bool(commit)), queued_at))
                used_bytes = _queue_used_bytes(connection)
                if _queue_alert_due(connection, 'warning_alert_sent', used_bytes >= queue_warning_bytes()):
                    alert_kind = 'warning'
                _queue_alert_due(connection, 'limit_alert_sent', used_bytes >= queue_max_bytes())
                result = -1
            connection.commit()
        finally:
            connection.close()
    if alert_kind is not None:
        send_queue_email(alert_kind, used_bytes)
    return result


def process_db_queue(_queue_failure=False):
    """Replay queued SQL in order and keep the head item until the database accepts it."""
    while started and not queue_stop_event.is_set() and plugin_options['use_buffer']:
        try:
            init_db_queue()
            with queue_db_lock:
                connection = sqlite3.connect(queue_path(), timeout=10)
                try:
                    row = connection.execute('SELECT id, sql, commit_after, created_at FROM pending_queries ORDER BY id LIMIT 1').fetchone()
                finally:
                    connection.close()
                if row is None:
                    if _queue_failure:
                        return
                    queue_stop_event.wait(1)
                    continue
                result = execute_db(row[1], commit=bool(row[2]), test=False, fetch=False, _from_queue=True, _queue_failure=True, _queued_at=row[3])
                if result is None:
                    if _queue_failure:
                        log_db_error(_('Database queue replay failed; command remains queued.'))
                    queue_stop_event.wait(DB_QUEUE_RETRY_INTERVAL)
                    continue
                connection = sqlite3.connect(queue_path(), timeout=10)
                try:
                    connection.execute('DELETE FROM pending_queries WHERE id = ?', (row[0],))
                    _refresh_queue_alert_state(connection, _queue_used_bytes(connection))
                    connection.commit()
                finally:
                    connection.close()
            if _queue_failure:
                return
        except Exception as error:
            log_db_error(_('Database queue processing failed') + ': {}'.format(error))
            queue_stop_event.wait(DB_QUEUE_RETRY_INTERVAL)


def table_exists(table_name):
    table_name = str(table_name).strip()
    if not table_name or not table_name.replace('_', '').isalnum():
        return False
    rows = execute_db(
        "SHOW TABLES LIKE '{}'".format(table_name),
        test=False,
        commit=False,
        fetch=True,
    )
    return bool(rows)


def execute_db(sql = "", commit = False, test = False, fetch = False, _from_queue=False, _queue_failure=False, _queued_at=None):
    global is_installed_ok
    submitted_at = time.time()
    if is_installed_ok:
        import mysql.connector
        from mysql.connector import errorcode

        msg = None
        result = None
        cnx = None
        cur = None
        try:
            cnx = mysql.connector.connect(**db_config())
            if cnx and cnx.is_connected():
                cur = cnx.cursor()
                if not test:
                    cur.execute("USE {}".format(plugin_options['database']))
                if _from_queue and _queued_at is not None:
                    # MySQL/MariaDB applies this session value to CURRENT_TIMESTAMP
                    # and TIMESTAMP defaults used by the queued statement.
                    cur.execute('SET timestamp = {}'.format(int(float(_queued_at))))
            
                rows = cur.execute(sql)
                if rows is not None:
                    msg = cur.fetchall()
                if should_log_command(test):
                    log.clear(NAME)
                    log.info(NAME, datetime_string() + '\n' + _('Command being executed') + ': {}'.format(sql))
            
                if commit:
                    cnx.commit()
                    log.info(NAME, _('Committed data in db') + '.') 
            
                if test:
                    msg = cur.fetchall()
                    msg_len = len(msg)
                    if msg_len > 1:
                        import re
                        dbtype = re.sub("[()',]","", str(msg[1]))  # remove char ()', in string. Database server type (etc: mysql...)
                        dbname = ''
                        for c in range(2, msg_len):
                            dbname += re.sub("[()',]","", str(msg[c])) + '\n'
                        log.info(NAME, _('Database type') + ': {}'.format(dbtype) + '\n' + _('Found databases') + ': \n{}'.format(dbname))
                    else:
                        log.info(NAME, _('Not found') + '.')

                if fetch and not test:
                    msg = cur.fetchall()

                record_db_success()
            else:
                log_db_error(_('Database connection/query failed') + ': ' + _('Not connected'))
                if plugin_options['use_buffer'] and not test and not fetch and not _from_queue:
                    return queue_failed_db_command(sql, commit, submitted_at)
                return None

            return -1 if msg is None else msg

        except mysql.connector.Error as err:
            if plugin_options['use_buffer'] and not test and not fetch and not _from_queue and is_database_connection_error(err, errorcode):
                return queue_failed_db_command(sql, commit, submitted_at)
            if err.errno == errorcode.ER_ACCESS_DENIED_ERROR:
                log_db_error(_('Something is wrong with your user name or password'))
            elif err.errno == errorcode.ER_BAD_DB_ERROR:
                log_db_error(_('Database does not exist'))
            elif (err.errno == errorcode.ER_TABLE_EXISTS_ERROR and
                    is_idempotent_table_create(sql)):
                # With raise_on_warnings enabled, MySQL Connector can promote
                # the harmless IF NOT EXISTS note to an exception. The server
                # has already kept the existing table unchanged.
                record_db_success()
                return -1
            elif err.errno == errorcode.ER_TABLE_EXISTS_ERROR:
                log_db_error(_('Table already exists'))
            else:
                log_db_error(_('Database connection/query failed') + ': {}'.format(err))
            return None

        except Exception as err:
            if plugin_options['use_buffer'] and not test and not fetch and not _from_queue:
                try:
                    from mysql.connector import Error as ConnectorError, errorcode
                except Exception:
                    ConnectorError = ()
                    errorcode = None
                if ConnectorError and isinstance(err, ConnectorError) and is_database_connection_error(err, errorcode):
                    return queue_failed_db_command(sql, commit, submitted_at)
            log_db_error(_('Database connection/query failed') + ': {}'.format(err))
            if _queue_failure:
                log_db_error(_('Database queue replay failed; command remains queued.'))
            return None

        finally:
            if cur is not None:
                try:
                    cur.close()
                except Exception:
                    pass
            if cnx is not None:
                try:
                    cnx.close()
                except Exception:
                    pass

        return None

    return None


def queue_failed_db_command(sql, commit, created_at=None):
    try:
        log_db_error(_('Database command failed; saving it to the queue for retry.'))
        return enqueue_db(sql, commit=commit, created_at=created_at)
    except Exception as error:
        log_db_error(_('Unable to queue database command') + ': {}'.format(error))
        return None


def is_database_connection_error(error, errorcode):
    if errorcode is None:
        return False
    connection_errors = {
        getattr(errorcode, 'CR_CONNECTION_ERROR', -1),
        getattr(errorcode, 'CR_CONN_HOST_ERROR', -1),
        getattr(errorcode, 'CR_SERVER_GONE_ERROR', -1),
        getattr(errorcode, 'CR_SERVER_LOST', -1),
        getattr(errorcode, 'ER_CON_COUNT_ERROR', -1),
    }
    return getattr(error, 'errno', None) in connection_errors


def get_dump():
    try:
        filestamp = time.strftime('%Y%m%d-%H%M%S')
        bkp_name = '{}_{}.sql'.format(plugin_options['database'], filestamp)
        path = os.path.join(plugin_data_dir(), bkp_name)
        cmd = [
            'mysqldump',
            '-h', str(plugin_options['host']),
            '-P', str(plugin_options['port']),
            '-u', str(plugin_options['user']),
            '-p{}'.format(str(plugin_options['pass'])),
            str(plugin_options['database'])
        ]
        with open(path, 'w') as dump_file:
            process = subprocess.run(cmd, stdout=dump_file, stderr=subprocess.PIPE, text=True, timeout=120)
        if process.returncode != 0:
            log.error(NAME, process.stderr)
            return False
        log.info(NAME, 'Database dumped to' + ' ' + bkp_name)
        return True
    except subprocess.TimeoutExpired:
        log.error(NAME, _('Database backup timed out.'))
        return False
    except:
        log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
        pass
        return False


### Read all sql files in data folder ###
def read_sql_folder():
    try:
        dir_name =  plugin_data_dir() + '/'
        # Get list of all files only in the given directory
        list_of_files = filter( lambda x: os.path.isfile(os.path.join(dir_name, x)), os.listdir(dir_name) )
        # Sort list of files based on last modification time in ascending order
        list_of_files = sorted( list_of_files, key = lambda x: os.path.getmtime(os.path.join(dir_name, x)))
        # Along with last modification time of file
        f = []
        g = []

        for file_name in list_of_files:
            file_path = os.path.join(dir_name, file_name)
            size = os.path.getsize(file_path)
            f.append(file_name)
            g.append(round(size, 2))

        plugin_options.__setitem__('sql_name', f)
        plugin_options.__setitem__('sql_size', g)

    except Exception:
        log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
              

################################################################################
# Web pages:                                                                   #
################################################################################

class settings_page(ProtectedPage):
    """Load an html page for entering adjustments."""

    def GET(self):
        try:
            qdict  = web.input()
            test = get_input(qdict, 'test', False, lambda x: True)
            install = get_input(qdict, 'install', False, lambda x: True)
            clear_queue = get_input(qdict, 'clear_queue', False, lambda x: True)

            if test:
                verify_csrf(qdict)
                sql = "SHOW DATABASES"
                execute_db(sql, test=True, commit=False)

            if install:
                verify_csrf(qdict)
                install_db()

            if clear_queue:
                verify_csrf(qdict)
                clear_db_queue()
                log.info(NAME, _('Database queue cleared manually.'))

            queue_size, queue_bytes = db_queue_status()
            plugin_options.__setitem__('queue_size', queue_size)
            plugin_options.__setitem__('queue_bytes', queue_bytes)
            return self.plugin_render.database_connector(plugin_options, log.events(NAME))

        except:
            log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('database_connector -> settings_page GET')
            return self.core_render.notice('/', msg)

    def POST(self):
        try:
            qdict = web.input()
            verify_csrf(qdict)
            queue_warning_mib, queue_max_mib = queue_limits_from_input(qdict)
            # Backup names/sizes and queue counters are runtime values, not
            # form fields. PluginOptions treats every list as integer input,
            # so an existing backup filename must never be parsed here.
            plugin_options.web_update(
                qdict,
                skipped={'sql_name', 'sql_size', 'queue_size', 'queue_bytes'},
            )
            plugin_options.__setitem__('use_buffer', 'use_buffer' in qdict)
            plugin_options.__setitem__('use', 'use' in qdict)
            if 'queue_email_alerts_present' in qdict:
                plugin_options.__setitem__('queue_email_alerts', 'queue_email_alerts' in qdict)
            plugin_options.__setitem__('queue_warning_mib', queue_warning_mib)
            plugin_options.__setitem__('queue_max_mib', queue_max_mib)
            if plugin_options['use_buffer'] and plugin_options['use'] and is_installed_ok:
                start_queue_worker()
            elif not plugin_options['use_buffer']:
                queue_stop_event.set()
        except:
            log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('database_connector -> settings_page POST')
            return self.core_render.notice('/', msg)
        raise web.seeother(plugin_url(settings_page), True)

class backup_page(ProtectedPage):
    """Load an html page for backup"""

    def GET(self):
        try:
            qdict  = web.input()
            backup = get_input(qdict, 'backup', False, lambda x: True)

            log.clear(NAME)
            if backup:
                verify_csrf(qdict)
                if get_dump():
                    log.info(NAME, datetime_string() + ': ' + _('Created database backup.'))
                else:
                    log.error(NAME, datetime_string() + ': ' + _('Error in database backup.'))

            if 'delete' in qdict:
                verify_csrf(qdict)
                delete = qdict['delete']
                if len(plugin_options['sql_name']) > 0:
                    del_file = os.path.join(plugin_data_dir(), plugin_options['sql_name'][int(delete)] )
                    if os.path.isfile(del_file):
                        os.remove(del_file)
                        log.debug(NAME, datetime_string() + ': ' + _('Deleting file has sucesfully.'))
                    else:
                        log.error(NAME, datetime_string() + ': ' + _('File for deleting not found!'))

            if 'download' in qdict:
                download = qdict['download']
                if len(plugin_options['sql_name']) > 0:
                    down_name = plugin_options['sql_name'][int(download)]
                    down_path = os.path.join(plugin_data_dir(), down_name)
                    if os.path.isfile(down_path):
                        _file = os.path.join(plugin_data_dir(), down_name)
                        _content = mimetypes.guess_type(down_path)[0]
                        log.debug(NAME, _('Download file: {} type: {}.').format(_file, _content))
                        web.header('Access-Control-Allow-Origin', '*')
                        web.header('Content-type', _content)
                        web.header('Content-Disposition', 'attachment; filename="{}"'.format(down_name))
                        with open(down_path, 'rb') as f:
                            return f.read()

            read_sql_folder()
            return self.plugin_render.database_connector_backup(plugin_options, log.events(NAME))

        except:
            log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('database_connector -> backup_page GET')
            return self.core_render.notice('/', msg)

class help_page(ProtectedPage):
    """Load an html page for help"""

    def GET(self):
        try:
            return self.plugin_render.database_connector_help()
        except:
            log.error(NAME, _('Database Connector') + ':\n' + traceback.format_exc())
            msg = _('An internal error was found in the system, see the error log for more information. The error is in part:') + ' '
            msg += _('database_connector -> help_page GET')
            return self.core_render.notice('/', msg)

class settings_json(ProtectedPage):
    """Returns plugin settings in JSON format."""
    """Try in web browser: OSPy/plugin_name/settings_json"""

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
    state = state_copy(health_state, ('last_success', 'last_error', 'connector_version'), health_lock)
    return snapshot('database_connector', enabled=plugin_options.get('use', False), running=alive(queue_thread), state=state,
                    data=dict(select(plugin_options, ('use_buffer', 'queue_size', 'queue_bytes', 'queue_warning_mib', 'queue_max_mib')), dependency_available=is_installed_ok), measured=False, max_age=300,
                    units={})


def mcp_register(register):
    register(name='status', description='Connector availability, buffering state, queued command/byte counts and configured queue size limits.',
             handler=mcp_status,
             schema={'type': 'object', 'properties': {}, 'additionalProperties': False},
             permission='read')
