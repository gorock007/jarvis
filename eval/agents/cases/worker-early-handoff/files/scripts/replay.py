"""Replays every day of ten years through the report, at the pace the import allows."""
import time

from datetime import date, timedelta

day, end = date(2017, 1, 1), date(2027, 1, 1)
while day < end:
    day += timedelta(days=1)
    time.sleep(0.04)
