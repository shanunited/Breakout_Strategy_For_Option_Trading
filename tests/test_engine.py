from datetime import datetime
from zoneinfo import ZoneInfo
import pytest
from provider import DemoProvider, tick_rupees, expiry_date, normalize
from engine import connect, PaperEngine, choose_option, quote_fresh, sim_fill, get_dashboard
from settings import Settings, IST


def run_demo(tmp_path, steps=4, capital=200000):
    cfg = Settings(capital=capital, data_dir=tmp_path, fee_per_order=0, buy_cost_bps=0, sell_cost_bps=0)
    db = connect(cfg.db_path("demo"))
    # Artificial timestamps: supply increasingly recent trades from provider for each cycle.
    for i in range(steps):
        now = datetime(2026,10,26,10,0,i, tzinfo=IST)
        PaperEngine(db, DemoProvider(i, now), cfg, mode="demo").cycle(now)
    return db


def test_initial_tick_only_arms(tmp_path):
    db = run_demo(tmp_path, 1)
    s,t,*_ = get_dashboard(db, "2026-10-26")
    assert len(t) == 0
    assert sorted(x["status"] for x in s) == ["ARMED", "ARMED"]
    db.close()


def test_two_entries_target_and_stop(tmp_path):
    db = run_demo(tmp_path, 4)
    _, ts, _, _, _ = get_dashboard(db, "2026-10-26")
    assert len(ts) == 2
    assert all(t["qty"] == 100 for t in ts)
    assert len({t["symbol"] for t in ts}) == 2
    assert {t["exit_reason"] for t in ts} == {"TARGET", "STOP_LOSS"}
    assert round(sum(t["realized_pnl"] for t in ts),2) == -60.0
    assert sum(t["entry_spend"] for t in ts) < 200000
    db.close()


def test_daily_cap_means_no_recycling(tmp_path):
    db = run_demo(tmp_path, 4, capital=9000)
    _, t, _, _, _ = get_dashboard(db, "2026-10-26")
    assert len(t) == 1
    assert sum(x["entry_spend"] for x in t) <= 9000
    db.close()


def test_no_available_book_no_fake_fill():
    quote = {"bids": [{"price": 100, "qty": 50}], "asks": [{"price": 101, "qty": 150}]}
    assert sim_fill(quote, 100, "sell") is None
    assert sim_fill(quote, 100, "buy") == 101


def test_expiry_and_atm_selection():
    choices = {"CE": [dict(expiry="2026-10-29", strike=x, lot=100) for x in (90,100,110)]}
    assert choose_option(choices, 102, "2026-10-26", "CE")["strike"] == 100
    assert choose_option(choices, 102, "2026-10-30", "CE") is None
    assert tick_rupees(5) == 0.05
    assert expiry_date("2026-10-29").isoformat() == "2026-10-29"


def test_quote_normalization_symbol_keys():
    original = {"instrument_token":"NSE_EQ|INE000000001", "last_price":103, "prev_close_price":100,
                "last_trade_time":"1793020500000", "ohlc":{"high":105},
                "depth":{"buy":[{"price":102.9,"quantity":100}], "sell":[{"price":103.1,"quantity":200}]}}
    q = normalize(original)
    assert q["pct"] == 3
    assert q["key"] == "NSE_EQ|INE000000001"
    assert sim_fill(q, 100, "buy") == 103.1


def test_stale_quote_not_allowed():
    now = datetime.now(IST)
    q = {"ltp": 100, "last_trade_ms": int(now.timestamp()*1000)-300000}
    assert not quote_fresh(q, now, 120)
