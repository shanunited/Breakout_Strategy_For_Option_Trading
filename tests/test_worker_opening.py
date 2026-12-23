"""Opening-clock regressions; isolated clocks/providers, never a live feed."""
from datetime import datetime,timedelta
from types import SimpleNamespace
from pathlib import Path
import importlib.util
import os
import sqlite3

import pytest

from settings import IST
from schedule import SessionSchedule,ExchangeSchedule
from worker_clock import current_window,next_open,opening_wait
import worker_clock
from v3_worker import prepare_open,worker_wait


OPEN=datetime(2026,12,21,9,15,tzinfo=IST)
SESSION=SessionSchedule(OPEN,OPEN.replace(hour=15,minute=30))
CONFIG=SimpleNamespace(use_websocket=True,stream_cycle_seconds=1,poll_seconds=15)


@pytest.mark.parametrize('seconds',[18,1,.1,.001])
@pytest.mark.parametrize('ok',[True,False])
def test_closed_or_error_wait_cannot_cross_open(seconds,ok):
    now=OPEN-timedelta(seconds=seconds)
    delay=worker_wait('MARKET_CLOSED' if ok else 'ERROR',ok,CONFIG,now,SESSION)
    assert 0<=delay<=seconds
    assert now+timedelta(seconds=delay)<=OPEN


def test_reproduce_091442_wakes_at_091500():
    now=OPEN-timedelta(seconds=18)
    while now<OPEN:
        # Include work before each wait, rather than assuming zero-cost cycles.
        now+=timedelta(milliseconds=7)
        now+=timedelta(seconds=worker_wait('MARKET_CLOSED',True,CONFIG,now,SESSION))
    assert now==OPEN


def test_closed_cycle_crossing_open_does_not_add_another_sleep():
    assert worker_wait('MARKET_CLOSED',True,CONFIG,OPEN+timedelta(milliseconds=3),SESSION)==0
    assert worker_wait('ERROR',False,CONFIG,OPEN+timedelta(milliseconds=3),SESSION)==15


def test_normal_cycle_and_closed_market_delays_are_preserved():
    assert worker_wait('LIVE_PAPER',True,CONFIG,OPEN+timedelta(minutes=1),SESSION)==1
    assert worker_wait('MARKET_CLOSED',True,CONFIG,OPEN-timedelta(minutes=5),SESSION)==30
    assert worker_wait('MARKET_CLOSED',True,CONFIG,OPEN,None)==30


def test_official_special_session_and_second_window():
    evening=SessionSchedule(OPEN.replace(hour=18,minute=0),OPEN.replace(hour=19,minute=0))
    special=ExchangeSchedule((SESSION,evening))
    now=evening.opened-timedelta(milliseconds=80)
    assert next_open(special,now)==evening.opened
    assert opening_wait(30,now,special)==pytest.approx(.08)
    assert current_window(special,evening.opened)==evening
    assert current_window(special,SESSION.closed) is None


def test_preparation_warms_only_inside_five_minute_window_and_once():
    calls=[]
    class Provider:
        feed_state='CONNECTED'
        def universe(self,day):calls.append(('universe',day));return {'EQ':'TEST'},{}
        def set_stream_keys(self,keys):calls.append(('keys',keys))
    db=sqlite3.connect(':memory:')
    db.executescript('CREATE TABLE trades(option_key,exit_at,quarantined_at); CREATE TABLE setups(day,option_key);')
    db.execute('INSERT INTO trades VALUES(?,NULL,NULL)',('ACTIVE_OPTION',))
    db.execute('INSERT INTO setups VALUES(?,?)',(OPEN.date().isoformat(),'LOCKED_OPTION'))
    provider=Provider()
    assert prepare_open(provider,db,SESSION,OPEN-timedelta(minutes=6)) is None
    assert calls==[]
    ready=prepare_open(provider,db,SESSION,OPEN-timedelta(minutes=5))
    assert ready==OPEN
    assert calls==[('universe',OPEN.date()),('keys',{'EQ','ACTIVE_OPTION','LOCKED_OPTION'})]
    assert prepare_open(provider,db,SESSION,OPEN-timedelta(seconds=2),ready)==OPEN
    assert len(calls)==2
    assert prepare_open(provider,db,None,OPEN-timedelta(seconds=2)) is None
    db.close()


def test_v4_wait_reaches_the_same_opening_and_clock_copies_match():
    path=Path(os.getenv('V4_CLOCK_PATH',str(Path(__file__).resolve().parents[1]/'momentum_v4/worker_clock.py')))
    spec=importlib.util.spec_from_file_location('v4_opening_clock',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    assert path.read_bytes()==Path(worker_clock.__file__).read_bytes()
    now=OPEN-timedelta(milliseconds=12)
    assert module.opening_wait(.05,now,SESSION)==pytest.approx(.012)
    assert module.current_window(SESSION,OPEN)==SESSION
