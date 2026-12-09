"""Unlimited-capital accounting: rupee P&L and exposure, no infinite denominator."""
from datetime import datetime
from v3_execution import D, ZERO, money
from v3_store import rows


def summary(db,day,include_history=True):
    session=db.execute('SELECT mode FROM sessions WHERE day=?',(day,)).fetchone()
    synthetic=bool(session and session[0]=='replay')
    trades=rows(db,'SELECT * FROM trades WHERE day=? ORDER BY entry_at',(day,))
    opened=[t for t in trades if t['exit_at'] is None]
    closed=[t for t in trades if t['exit_at'] is not None]
    realized=sum((D(t['net_pnl']) for t in closed),ZERO)
    gross_realized=sum((D(t['gross_pnl']) for t in closed),ZERO)
    known_net=sum((D(t['net_unrealized']) for t in opened if t['net_unrealized'] is not None),ZERO)
    known_gross=sum((D(t['gross_unrealized']) for t in opened if t['gross_unrealized'] is not None),ZERO)
    unknown=sum(t['net_unrealized'] is None for t in opened)
    purchases=sum((D(t['entry_price'])*t['qty'] for t in trades),ZERO)
    deployed=sum((D(t['entry_price'])*t['qty'] for t in opened),ZERO)
    turnover=purchases+sum((D(t['exit_price'])*t['qty'] for t in closed),ZERO)
    charges=sum((D(t['entry_fee'])+D(t['exit_fee'] or 0) for t in trades),ZERO)
    wins=[D(t['net_pnl']) for t in closed if D(t['net_pnl'])>0]
    losses=[D(t['net_pnl']) for t in closed if D(t['net_pnl'])<0]
    history=rows(db,'SELECT * FROM capital_history WHERE day=? ORDER BY happened_at',(day,)) if include_history else []
    stored_peak=db.execute('SELECT amount FROM exposure_peak WHERE day=?',(day,)).fetchone()
    peak_deployed=max([D(h['deployed']) for h in history]+[deployed,D(stored_peak[0]) if stored_peak else ZERO])
    peak=None;drawdown=ZERO
    for h in history:
        if h['net'] is None:
            peak=None
            continue
        value=D(h['net']);peak=value if peak is None else max(peak,value)
        drawdown=max(drawdown,peak-value)
    cached=db.execute('SELECT * FROM run_metrics WHERE day=?',(day,)).fetchone()
    if not include_history and cached:drawdown=D(cached['max_drawdown'])
    unknown_samples=sum(h['net'] is None for h in history) if include_history else cached['unknown_samples'] if cached else 0
    gaps=db.execute("SELECT COUNT(*) FROM state_events WHERE day=? AND event='DATA_GAP'",(day,)).fetchone()[0]
    holding=[(datetime.fromisoformat(t['exit_at'])-datetime.fromisoformat(t['entry_at'])).total_seconds() for t in closed]
    fills=rows(db,'''SELECT f.* FROM fills f JOIN trades t ON t.id=f.trade_id WHERE t.day=?''',(day,))
    def val(x):return float(money(x))
    return dict(day=day,mode='SYNTHETIC_REPLAY' if synthetic else 'LIVE_MARKET_PAPER',synthetic=synthetic,
        capital_limit='UNLIMITED',trade_count=len(trades),open_count=len(opened),
        closed_count=len(closed),wins=len(wins),losses=len(losses),win_rate=100*len(wins)/len(closed) if closed else 0,
        gross_purchases=val(purchases),deployed=val(deployed),peak_deployed=val(peak_deployed),turnover=val(turnover),
        realized=val(realized),gross_realized=val(gross_realized),known_unrealized=val(known_net),
        unrealized=None if unknown else val(known_net),net=None if unknown else val(realized+known_net),
        gross_net=None if unknown else val(gross_realized+known_gross),unknown_marks=unknown,charges=val(charges),
        average_win=val(sum(wins,ZERO)/len(wins)) if wins else None,
        average_loss=val(sum(losses,ZERO)/len(losses)) if losses else None,
        profit_factor=float(sum(wins,ZERO)/abs(sum(losses,ZERO))) if losses else None,
        profit_factor_note='No losing trades: ratio undefined' if not losses else 'Closed net gains / absolute closed net losses',
        maximum_observed_drawdown=val(drawdown),drawdown_unknown_samples=unknown_samples,
        observation_gap_events=gaps,coverage_incomplete=bool(gaps or unknown_samples),
        average_holding_seconds=sum(holding)/len(holding) if holding else None,
        largest_captured_premium_move=float(max((D(t['exit_price'])-D(t['entry_price']) for t in closed),default=ZERO)),
        spread_cost=val(sum((D(f['spread_cost']) for f in fills),ZERO)),
        depth_slippage=val(sum((D(f['depth_slippage']) for f in fills),ZERO)),
        extra_slippage=val(sum((D(f['extra_slippage']) for f in fills),ZERO)))
