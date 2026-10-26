"""NSE schedule intersected with the requested regular session; all decisions use IST."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from settings import IST


@dataclass(frozen=True)
class SessionSchedule:
    opened: datetime
    closed: datetime

    def contains(self, now):
        return self.opened <= now < self.closed

    def cutoff(self, configured):
        # A shortened session still has a pre-close liquidation window.
        return min(datetime.combine(self.opened.date(), configured, IST), self.closed-timedelta(minutes=10))


def regular_schedule(day, holidays=frozenset()):
    if day.weekday() >= 5 or day.isoformat() in holidays:
        return None
    return SessionSchedule(datetime.combine(day, time(9,15), IST), datetime.combine(day, time(15,30), IST))


def from_api(day, timings, holidays, configured_holidays=frozenset()):
    if day.isoformat() in configured_holidays:
        return None
    for item in holidays:
        if item.get('date') == day.isoformat() and set(item.get('closed_exchanges', [])) & {'NSE','NFO'}:
            return None
    # Both the cash and stock derivative markets must have a common session.
    nse = [r for r in timings if r.get('exchange') == 'NSE']
    nfo = [r for r in timings if r.get('exchange') == 'NFO']
    if not nse or not nfo:
        return None
    regular_open = datetime.combine(day,time(9,15),IST)
    regular_close = datetime.combine(day,time(15,30),IST)
    windows=[]
    for eq in nse:
        for fo in nfo:
            start=max(regular_open, datetime.fromtimestamp(eq['start_time']/1000,IST), datetime.fromtimestamp(fo['start_time']/1000,IST))
            end=min(regular_close, datetime.fromtimestamp(eq['end_time']/1000,IST), datetime.fromtimestamp(fo['end_time']/1000,IST))
            if start < end:
                windows.append(SessionSchedule(start,end))
    # Out-of-hours Muhurat/special sessions are deliberately not traded.
    return max(windows, key=lambda w: w.closed-w.opened) if windows else None
