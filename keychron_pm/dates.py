"""Resolve relative dates. Weeks start on Monday."""

from datetime import datetime, timedelta
import re

WEEKDAY = {'一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6}
PHRASE = re.compile(r'^(今天|明天|后天|(本|下)周([一二三四五六日天])|(\d{4})-(\d{2})-(\d{2})|(\d{1,2})/(\d{1,2}))$')


def resolve_phrase(phrase, today):
    """Return a date, or None when the phrase is not a single date."""
    if hasattr(today, 'date'):
        today = today.date()
    matched = PHRASE.fullmatch(phrase or '')
    if not matched:
        return None
    if phrase == '今天':
        return today
    if phrase == '明天':
        return today + timedelta(days=1)
    if phrase == '后天':
        return today + timedelta(days=2)
    if matched.group(2):
        target = WEEKDAY[matched.group(3)]
        monday = today - timedelta(days=today.weekday())
        if matched.group(2) == '下':
            monday += timedelta(days=7)
        return monday + timedelta(days=target)
    if matched.group(4):
        return datetime(int(matched.group(4)), int(matched.group(5)), int(matched.group(6))).date()
    month, day = int(matched.group(7)), int(matched.group(8))
    return datetime(today.year, month, day).date()


def parse_cycle(text):
    """Return cycle_kind, weekday for 每天 or 每周X."""
    if text == '每天':
        return 'daily', None
    if text.startswith('每周') and len(text) == 3 and text[2] in WEEKDAY:
        return 'weekly', WEEKDAY[text[2]]
    raise ValueError('bad cycle')


def next_run(kind, hhmm, weekday, zone, now):
    hour, minute = (int(part) for part in hhmm.split(':'))
    if hour > 23 or minute > 59:
        raise ValueError('bad time')
    local = now.astimezone(zone)
    if kind == 'daily':
        candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if candidate <= local:
            candidate += timedelta(days=1)
        return candidate
    days = (weekday - local.weekday()) % 7
    candidate = (local + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        candidate += timedelta(days=7)
    return candidate
