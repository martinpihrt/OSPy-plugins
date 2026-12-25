"""Pure MCP snapshot of a completed, accepted wind measurement."""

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


def snapshot(settings, running, health, now):
    sample = health.get("mcp_sample") or {}
    source = settings.get("source", "pcf8583")
    enabled = bool(settings.get("use_wind_monitor"))
    sampled = number(sample.get("last_reading"))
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
    speed = number(sample.get("speed_mps"))
    kmh = number(speed * 3.6) if speed is not None else None
    error = bool(
        health.get("fault_active")
        or (health.get("last_error", 0) > (sampled or 0))
        or (health.get("last_rejected", 0) > (sampled or 0))
    )
    if not enabled:
        status = "disabled"
    elif not running:
        status = "worker_stopped"
    elif error:
        status = "error"
    elif (
        speed is None
        or kmh is None
        or speed < 0
        or age is None
        or measured_at is None
        or sample.get("source") != source
    ):
        status = "unavailable"
    elif age > MAX_AGE_SECONDS:
        status = "stale"
    else:
        status = "ok"
    valid = status == "ok"
    unit = "km/h" if settings.get("use_kmh") else "m/s"
    return dict(
        enabled=enabled,
        worker_running=bool(running),
        source=source,
        measurement_source=sample.get("source"),
        status=status,
        measurement_valid=valid,
        max_age_seconds=MAX_AGE_SECONDS,
        speed_mps=speed if valid else None,
        speed_kmh=round(kmh, 3) if valid else None,
        value=(round(kmh, 3) if unit == "km/h" else speed) if valid else None,
        unit=unit,
        last_value_mps=speed,
        measured_at=measured_at,
        last_sample_unix=sampled,
        age_seconds=round(age, 3) if age is not None else None,
        maximum_mps=number(sample.get("maximum_mps")),
        maximum_at=sample.get("maximum_at"),
        trend=sample.get("trend", "unknown") if valid else "unknown",
        measurement_seconds=number(sample.get("measurement_seconds")),
        raw_pulses=number(sample.get("raw_pulses")) if source == "pcf8583" else None,
        wind_force=(
            number(sample.get("wind_force")) if source == "rs485" and valid else None
        ),
        fault_active=bool(health.get("fault_active")),
    )
