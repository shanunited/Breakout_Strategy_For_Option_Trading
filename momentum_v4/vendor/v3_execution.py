"""Decimal money, actual contract tick sizes and visible-depth paper fills."""
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING, ROUND_HALF_UP, InvalidOperation

ZERO=Decimal('0')
CENT=Decimal('.01')


def D(value):
    try:
        result=Decimal(str(value))
        if result.is_finite():return result
    except (InvalidOperation,ValueError,TypeError):pass
    raise ValueError('Non-finite or missing financial value')


def money(value):return D(value).quantize(CENT,rounding=ROUND_HALF_UP)


def tick_round(value,tick,up=False):
    tick=D(tick)
    if tick<=0:raise ValueError('Positive exchange tick required')
    return (D(value)/tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*tick


def stop_level(watermark,tick):
    theoretical=D(watermark)*D('.95')
    effective=max(D(tick),tick_round(theoretical,tick))
    distance=(D(watermark)-effective)/D(watermark)*100
    return theoretical,effective,distance


def fees(config,price,qty,side):
    bps=config.buy_cost_bps if side=='buy' else config.sell_cost_bps
    return money(D(config.fee_per_order)+D(price)*qty*D(bps)/10000)


def levels(quote,side,tick):
    out=[]
    for level in quote.get('asks' if side=='buy' else 'bids',[]):
        try:
            price,qty=D(level['price']),int(level['qty'])
            if price>0 and qty>0 and abs(price-tick_round(price,tick))<=D(tick)*D('.000001'):
                out.append((price,qty))
        except (ValueError,KeyError,TypeError):continue
    return sorted(out,key=lambda item:item[0],reverse=side=='sell')


def fill(quote,qty,side,tick,config):
    """One full lot or no fill; optional adverse slippage is explicit, not hidden."""
    if side not in {'buy','sell'} or qty<=0:raise ValueError('Invalid paper fill')
    book=levels(quote,side,tick)
    remaining,total=qty,ZERO
    for price,size in book:
        take=min(remaining,size);total+=price*take;remaining-=take
        if not remaining:break
    if remaining:return None
    observed=total/qty
    adverse=D(config.slippage_ticks)*D(tick)
    executed=observed+adverse if side=='buy' else max(D(tick),observed-adverse)
    bids,asks=levels(quote,'sell',tick),levels(quote,'buy',tick)
    midpoint=(bids[0][0]+asks[0][0])/2 if bids and asks else None
    spread=(book[0][0]-midpoint if side=='buy' else midpoint-book[0][0])*qty if midpoint is not None else ZERO
    depth=(observed-book[0][0] if side=='buy' else book[0][0]-observed)*qty
    return dict(price=executed,observed_vwap=observed,fee=fees(config,executed,qty,side),
                spread_cost=money(spread),depth_slippage=money(depth),
                extra_slippage=money(abs(executed-observed)*qty))


def spread_pct(quote,tick):
    bids,asks=levels(quote,'sell',tick),levels(quote,'buy',tick)
    if not bids or not asks or asks[0][0]<bids[0][0]:return None
    return 200*(asks[0][0]-bids[0][0])/(asks[0][0]+bids[0][0])
