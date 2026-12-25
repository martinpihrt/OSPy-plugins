"""Pure, bounded read-only presentation of cached air probe samples."""

import datetime
import math

MAX_AGE_SECONDS = 30


def number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:
        return None


def reading(identifier, name, value, unit, sampled, enabled, running, now, error=0):
    value = number(value)
    probe_error = value == -127 or (
        unit == "%" and value is not None and not 0 <= value <= 100
    )
    if probe_error:
        value = None
    sampled = number(sampled)
    sampled = sampled if sampled is not None and sampled > 0 else None
    age = now - sampled if sampled is not None else None
    age = age if age is not None and age >= 0 else None
    try:
        measured_at = (
            datetime.datetime.fromtimestamp(sampled, datetime.timezone.utc).isoformat()
            if sampled
            else None
        )
    except (ValueError, OverflowError, OSError):
        measured_at = None
    if not enabled:
        status = "disabled"
    elif not running:
        status = "worker_stopped"
    elif error and error >= (sampled or 0):
        status = "error"
    elif probe_error:
        status = "probe_error"
    elif value is None or age is None or measured_at is None:
        status = "unavailable"
    elif age > MAX_AGE_SECONDS:
        status = "stale"
    else:
        status = "ok"
    return dict(
        id=identifier,
        name=str(name),
        enabled=bool(enabled),
        value=value if status == "ok" else None,
        last_value=value,
        unit=unit,
        measured_at=measured_at,
        last_sample_unix=sampled,
        age_seconds=round(age, 3) if age is not None else None,
        status=status,
        measurement_valid=status == "ok",
    )


def snapshot(settings, running, dht, ds_values, ds_times, now):
    enabled = bool(settings.get("enabled"))
    dht_enabled = enabled and bool(settings.get("enable_dht"))
    label = settings.get("label", "DHT")
    entries = [
        reading(
            "dht-temperature",
            label,
            dht.get("temperature"),
            "C",
            dht.get("last_sample"),
            dht_enabled,
            running,
            now,
            dht.get("last_error", 0),
        ),
        reading(
            "dht-humidity",
            label,
            dht.get("humidity"),
            "%",
            dht.get("last_sample"),
            dht_enabled,
            running,
            now,
            dht.get("last_error", 0),
        ),
    ]
    for index in range(6):
        entries.append(
            reading(
                "ds-{}".format(index),
                settings.get("label_ds{}".format(index), "DS{}".format(index + 1)),
                ds_values[index],
                "C",
                ds_times[index],
                enabled
                and bool(settings.get("ds_enabled"))
                and bool(settings.get("ds{}_enabled".format(index))),
                running,
                now,
            )
        )
    return dict(
        enabled=enabled,
        worker_running=bool(running),
        max_age_seconds=MAX_AGE_SECONDS,
        readings=entries,
    )
