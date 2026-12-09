"""Archived V2 finite-capital accounting; V3 uses v3_analytics and unlimited capital."""


def metrics(trades, config):
    opened = [t for t in trades if not t["exit_at"]]
    closed = [t for t in trades if t["exit_at"]]
    spent = round(sum(t["entry_spend"] for t in trades), 2)
    deployed = round(sum(t["entry_spend"] for t in opened), 2)
    realized = round(sum(t["realized_pnl"] or 0 for t in closed), 2)
    unrealized = round(sum(t["mark_pnl"] or 0 for t in opened), 2)
    cash = round(config.capital + realized - deployed, 2)
    remaining = max(0, cash) if config.recycle_capital else max(0, round(config.capital-spent, 2))
    wins = sum((t["realized_pnl"] or 0) > 0 for t in closed)
    losses = sum((t["realized_pnl"] or 0) < 0 for t in closed)
    return dict(starting_budget=config.capital, spent=spent, deployed=deployed,
                remaining=remaining, available=cash, realized=realized, unrealized=unrealized,
                net=round(realized+unrealized, 2), trade_count=len(trades), open_count=len(opened),
                wins=wins, losses=losses, win_rate=100*wins/len(closed) if closed else 0,
                unknown_marks=sum(t["mark_pnl"] is None for t in opened),
                charges=round(sum(t["entry_fee"]+(t["exit_fee"] or 0) for t in trades), 2))


def rejection(state, spend, config):
    if spend > min(state["available"], state["remaining"]) + 1e-8:
        return "Rejected — capital limit"
    if config.max_open and state["open_count"] >= config.max_open:
        return "Rejected — position limit"
    if config.max_trades and state["trade_count"] >= config.max_trades:
        return "Rejected — trade limit"
    if config.max_daily_loss and state["net"] <= -config.max_daily_loss:
        return "Rejected — daily loss limit"
    if state["unknown_marks"]:
        return "Rejected — stale position valuation"
    return ""
