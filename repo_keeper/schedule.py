"""Backup schedules use local wall-clock times in the configured IANA zone."""
import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

INTERVALS = (1, 2, 3, 4, 6, 8, 12)
KEYS = ("frequency", "time", "hours", "weekday", "timezone")


def atomic_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as tmp:
        pending = Path(tmp.name)
        try:
            json.dump(value, tmp, ensure_ascii=True)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


def validate(data):
    if not isinstance(data, dict) or set(data) != set(KEYS):
        raise ValueError("定时设置字段不完整")
    if data["frequency"] not in ("daily", "weekly", "interval"):
        raise ValueError("请选择有效的备份频率")
    if not isinstance(data["time"], str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", data["time"]):
        raise ValueError("时间格式应为 HH:MM")
    if type(data["hours"]) is not int or data["hours"] not in INTERVALS:
        raise ValueError("请选择有效的小时间隔")
    if type(data["weekday"]) is not int or not 0 <= data["weekday"] <= 6:
        raise ValueError("请选择有效的星期")
    if not isinstance(data["timezone"], str):
        raise ValueError("请选择有效的时区")
    try:
        ZoneInfo(data["timezone"])
    except (KeyError, ValueError):
        raise ValueError("请输入有效的 IANA 时区，例如 Asia/Shanghai") from None
    return data


def get_schedule(cfg):
    path = cfg.data / "schedule.json"
    if path.exists():
        data = json.loads(path.read_text())
        validate({key: data[key] for key in KEYS})
        return data
    return dict(frequency="daily", time=cfg.schedule, hours=6, weekday=0,
                timezone=cfg.timezone, effective_at=None)


def save_schedule(cfg, data, now):
    value = dict(validate(data), effective_at=now.timestamp())
    atomic_json(cfg.data / "schedule.json", value)
    return value


def bounds(schedule, now):
    """Return the most recent and next distinct execution times as Unix timestamps."""
    zone = ZoneInfo(schedule["timezone"])
    local = now.astimezone(zone)
    anchor = local.date()
    hour, minute = map(int, schedule["time"].split(":"))
    if schedule["frequency"] == "weekly":
        anchor -= timedelta(days=(anchor.weekday() - schedule["weekday"]) % 7)
        step = timedelta(days=7)
    elif schedule["frequency"] == "interval":
        step = timedelta(hours=schedule["hours"])
    else:
        step = timedelta(days=1)
    base = datetime.combine(anchor, datetime.min.time()).replace(hour=hour, minute=minute)
    count = (local.replace(tzinfo=None) - base) // step
    due = base + count * step
    timestamp = lambda value: value.replace(tzinfo=zone, fold=0).timestamp()
    while timestamp(due) > now.timestamp():
        due -= step
    later = due + step
    # Skip duplicate instants when the clocks spring forward.
    while timestamp(later) <= now.timestamp():
        later += step
    return timestamp(due), timestamp(later)


def moment(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).isoformat()
