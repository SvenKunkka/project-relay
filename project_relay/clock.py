"""Shanghai wall clock for the CLI, and a fixed clock injected by tests."""

from datetime import datetime
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo('Asia/Shanghai')
# Monday. 本周五 is 2026-12-25. 下周五 is 2027-01-01.
DEMO_NOW = datetime(2026, 12, 21, 9, 0, tzinfo=SHANGHAI)


def wall_now():
    """Current time in Asia/Shanghai. The CLI schedules with this clock. Tests inject DEMO_NOW."""
    return datetime.now(SHANGHAI)
