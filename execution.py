"""Paper execution walks observed depth. No brokerage order API exists here."""
from math import isfinite


def positive(value):
    return isinstance(value, (int, float)) and isfinite(value) and value > 0


def valid_levels(q, side):
    return sorted((d for d in (q or {}).get("asks" if side == "buy" else "bids", [])
                   if positive(d.get("price")) and positive(d.get("qty"))),
                  key=lambda d: d["price"], reverse=side == "sell")


def sim_fill(quote, qty, side):
    """All-or-none VWAP of currently visible depth; no extra invented slippage."""
    if side not in {"buy", "sell"} or qty < 1:
        return None
    remaining, total = qty, 0.0
    for d in valid_levels(quote, side):
        take = min(remaining, int(d["qty"]))
        total += take * d["price"]
        remaining -= take
        if not remaining:
            return round(total / qty, 6)
    return None


def spread_pct(q):
    bids, asks = valid_levels(q, "sell"), valid_levels(q, "buy")
    if not bids or not asks or asks[0]["price"] < bids[0]["price"]:
        return float("inf")
    bid, ask = bids[0]["price"], asks[0]["price"]
    return 200 * (ask-bid)/(ask+bid)


def costs(config, price, qty, side):
    bps = config.buy_cost_bps if side == "buy" else config.sell_cost_bps
    return round(config.fee_per_order + price * qty * bps / 10000, 2)


def attribution(q, qty, side, fill):
    bids, asks = valid_levels(q, "sell"), valid_levels(q, "buy")
    if not bids or not asks:
        return 0.0, 0.0
    best = asks[0]["price"] if side == "buy" else bids[0]["price"]
    mid = (bids[0]["price"] + asks[0]["price"])/2
    spread = (best-mid if side == "buy" else mid-best)*qty
    slip = (fill-best if side == "buy" else best-fill)*qty
    return round(spread, 2), round(slip, 2)
