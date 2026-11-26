"""带时区时刻的解析与计算工具。"""

from datetime import datetime, timedelta

_MINUTES = timedelta(minutes=1)


def parse(value):
    """解析 ISO 8601 时刻，要求带时区偏移。"""
    if value is None:
        return None
    instant = datetime.fromisoformat(value)
    if instant.utcoffset() is None:
        raise ValueError(f"时刻必须带时区: {value}")
    return instant


def plus_minutes(instant, minutes):
    return instant + (minutes * _MINUTES)


def iso(instant):
    """稳定序列化：保留 UTC 偏移表达。"""
    if instant is None:
        return None
    return instant.isoformat()


def now_utc():
    return datetime.now().astimezone()
