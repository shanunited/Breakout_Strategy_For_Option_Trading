"""NSE schedule intersected with the requested regular session; all decisions use IST."""
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from settings import IST


@dataclass(frozen=True)
class ExchangeSchedule:
    """V3 honours every confirmed common NSE/NFO window, including specials."""
    windows: tuple
    @property
    def opened(self):return self.windows[0].opened
    @property
    def closed(self):return self.windows[-1].closed
    def contains(self,now):return any(w.contains(now) for w in self.windows)
    def cutoff(self,configured):
        proposed=datetime.combine(self.opened.date(),configured,IST)
        return self.closed-timedelta(minutes=10) if proposed<=self.opened else min(proposed,self.closed-timedelta(minutes=10))


def official_schedule(day,timings,holidays,configured_holidays=frozenset()):
    if day.isoformat() in configured_holidays:return None
    source=timings
    for item in holidays:
        if item.get('date')!=day.isoformat():continue
        if set(item.get('closed_exchanges',[])) & {'NSE','NFO'}:return None
        opened=item.get('open_exchanges') or []
        if {'NSE','NFO'}<={r.get('exchange') for r in opened}:source=opened
    windows=[]
    for equity in [r for r in source if r.get('exchange')=='NSE']:
        for future in [r for r in source if r.get('exchange')=='NFO']:
            start=max(datetime.fromtimestamp(r['start_time']/1000,IST) for r in [equity,future])
            end=min(datetime.fromtimestamp(r['end_time']/1000,IST) for r in [equity,future])
            if start.date()!=day or end.date()!=day or start>=end:continue
            regular_open=datetime.combine(day,time(9,15),IST);regular_close=datetime.combine(day,time(15,30),IST)
            if start<regular_close and end>regular_open:
                start=max(start,regular_open);end=min(end,regular_close)
            windows.append(SessionSchedule(start,end))
    merged=[]
    for window in sorted(set(windows),key=lambda w:w.opened):
        if merged and window.opened<=merged[-1].closed:
            merged[-1]=SessionSchedule(merged[-1].opened,max(merged[-1].closed,window.closed))
        else:merged.append(window)
    return ExchangeSchedule(tuple(merged)) if merged else None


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
