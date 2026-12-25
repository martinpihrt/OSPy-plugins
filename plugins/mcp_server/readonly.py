"""Bounded presentation helpers for explicitly registered cached plug-in data.

No device reads, network requests, commands, history scans or option writes.
Each caller chooses its public fields; this module never inspects a module.
"""
from datetime import datetime, timezone
from itertools import islice
import math
import re
import time

MAX_ITEMS = 256
MAX_NODES = 12000
MAX_DEPTH = 10
MAX_TEXT = 256
PRIVATE = re.compile(r'password|passwd|secret|token|credential|authorization|api.?key|private.?key|cookie|emlpwd|ftppass', re.I)


def finite_number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def clean(value, depth=0, budget=None):
    budget = [MAX_NODES] if budget is None else budget
    budget[0] -= 1
    if budget[0] < 0 or depth > MAX_DEPTH:
        return None
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        # Never forward a credential-bearing URL or raw HTTP diagnostic text.
        if '://' in value or 'Bearer ' in value or 'Basic ' in value:
            return None
        return value[:MAX_TEXT]
    if isinstance(value, dict):
        return {str(key)[:80]: clean(child, depth + 1, budget)
                for key, child in islice(value.items(), MAX_ITEMS)
                if isinstance(key, (str, int)) and not PRIVATE.search(str(key))}
    if isinstance(value, (list, tuple)):
        return [clean(child, depth + 1, budget) for child in value[:MAX_ITEMS]]
    # Do not call str/repr on unknown objects (connections, drivers, credentials).
    return None


def select(source, fields):
    """Copy only the public keys named by a plug-in's source code."""
    if source is None:
        return {}
    return clean({key: source.get(key) for key in fields})


def state_copy(source, fields, lock=None):
    if lock is None:
        return select(source, fields)
    if not lock.acquire(timeout=0.05):
        return {'cache_busy': True}
    try:
        return select(source, fields)
    finally:
        lock.release()


def alive(worker):
    return worker is not None and worker.is_alive()


def worker_values(worker, fields):
    return select(worker.status if worker is not None else None, fields)


def snapshot(plugin, enabled=True, running=None, state=None, data=None,
             observed=None, max_age=300, measured=False, units=None):
    now = time.time()
    state = clean(state or {})
    data = clean(data or {})
    sampled = observed
    if sampled is None:
        candidates = [state.get(key) for key in (
            'last_success', 'last_cycle', 'last_read', 'last_reading', 'last_sample',
            'last_refresh', 'last_check', 'last_poll', 'last_test', 'last_calculation')]
        sampled = max((value for value in candidates
                       if finite_number(value) and value > 0), default=None)
    if not finite_number(sampled) or sampled <= 0:
        sampled = None
    age = now - sampled if sampled is not None else None
    try:
        measured_at = datetime.fromtimestamp(sampled, timezone.utc).isoformat() if sampled else None
    except (ValueError, OverflowError, OSError):
        measured_at = None
    last_error = state.get('last_error')
    if not enabled:
        status = 'disabled'
    elif running is False:
        status = 'worker_stopped'
    elif state.get('cache_busy'):
        status = 'busy'
    elif finite_number(last_error) and last_error > (sampled or 0):
        status = 'error'
    elif measured and (age is None or age < 0 or measured_at is None):
        status = 'unavailable'
    elif measured and age > max_age:
        status = 'stale'
    else:
        status = 'ok'
    valid = status == 'ok' and (not measured or sampled is not None)
    return dict(plugin=plugin, enabled=bool(enabled), worker_running=running,
                status=status, state=state, data=data if valid or not measured else None,
                last_values=data if measured else None, measurement_valid=valid if measured else None,
                observed_at=measured_at, last_sample_unix=sampled,
                age_seconds=round(age, 3) if age is not None and age >= 0 else None,
                max_age_seconds=max_age if measured else None, units=clean(units or {}))


def cached_sources():
    """Known read-only adapters only; never import or start a stopped plug-in."""
    import plugins
    result = {}
    for owner in ('air_temp_humi', 'current_loop_tanks_monitor', 'tank_monitor',
                  'wind_monitor', 'shelly_cloud_integrator'):
        if owner in plugins.running():
            module = plugins.get(owner)
            hook = getattr(module, 'mcp_status', None)
            if callable(hook):
                result[owner] = hook()
    from api.v1.api import _sensor_data, _sensor_snapshot
    result['ospy_sensors'] = [_sensor_data(sensor) for sensor in islice(_sensor_snapshot(), MAX_ITEMS)]
    return clean(result)
