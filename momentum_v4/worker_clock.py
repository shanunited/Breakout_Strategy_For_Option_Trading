"""Session-opening deadlines only; no market requests or trading decisions."""


def session_windows(schedule):
    if schedule is None:
        return ()
    return getattr(schedule, 'windows', (schedule,))


def current_window(schedule, now):
    return next((window for window in session_windows(schedule)
                 if window.opened <= now < window.closed), None)


def next_open(schedule, now):
    return min((window.opened for window in session_windows(schedule)
                if window.opened > now), default=None)


def opening_wait(delay, now, schedule):
    """Never sleep across a known opening; recheck each second in its last minute.

    The confirmed calendar remains responsible for holidays and special sessions.
    This changes wake-up timing, not whether a session may be traded.
    """
    delay = max(0.0, float(delay))
    target = next_open(schedule, now)
    if target is None:
        return delay
    remaining = (target - now).total_seconds()
    return min(delay, remaining, 1.0) if remaining <= 60 else min(delay, remaining)
