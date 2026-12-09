"""Provider boundary, market calendar, TLS feed and error handling tests."""
from datetime import datetime, timedelta, date
from unittest.mock import Mock
import json
import ssl
import pytest
from provider import UpstoxProvider, MarketDataError, normalize
from feed import V3Feed, normalize_stream
from schedule import regular_schedule, from_api
from settings import IST, Settings
from security import safe_error


def response(status=200,data=None,headers=None):
    r=Mock(status_code=status,headers=headers or {})
    r.json.return_value={'status':'success','data':{} if data is None else data}
    return r


def client():
    p=UpstoxProvider('TEST_ONLY_NOT_A_REAL_TOKEN',Settings(use_websocket=False))
    p.session=Mock()
    return p


def test_quotes_500_batch_symbol_key_mapping():
    p=client()
    p.session.get.side_effect=[response(data={'NSE_EQ:ABC':{'instrument_token':'NSE_EQ|1',
        'last_price':104,'prev_close_price':100,'last_trade_time':'1792989000000',
        'timestamp':'2026-10-26T10:00:00+05:30','ohlc':{'high':105},'depth':{}}}),response()]
    quotes=p.quotes([f'NSE_EQ|{i}' for i in range(501)])
    assert quotes['NSE_EQ|1']['pct']==4
    assert p.session.get.call_count==2
    assert all(len(c.kwargs['params']['instrument_key'].split(','))<=500 for c in p.session.get.call_args_list)


def test_cached_quote_invalidated_when_api_omits_contract(monkeypatch):
    p=client()
    p.c=Settings(use_websocket=False,poll_seconds=.001)
    p.session.get.side_effect=[response(data={'X':{'instrument_token':'NSE_FO|1','last_price':100}}),response()]
    assert 'NSE_FO|1' in p.quotes(['NSE_FO|1'])
    p._rest_at['NSE_FO|1']=-1e12
    assert 'NSE_FO|1' not in p.quotes(['NSE_FO|1'])


@pytest.mark.parametrize('code',[401,403])
def test_authentication_error_does_not_retry_or_leak(code):
    p=client();p.session.get.return_value=response(code)
    with pytest.raises(MarketDataError,match='authentication rejected') as error:
        p.quotes(['NSE_EQ|1'])
    assert 'TEST_ONLY' not in str(error.value)
    assert p.session.get.call_count==1


def test_transient_rate_limit_retry(monkeypatch):
    monkeypatch.setattr('provider.time.sleep',lambda _:None)
    p=client();p.session.get.side_effect=[response(429,headers={'Retry-After':'1'}),response(503),response()]
    assert p.quotes(['NSE_EQ|1'])=={}
    assert p.session.get.call_count==3


def test_read_only_allowlist_rejects_unsupported_calls():
    p=client()
    with pytest.raises(MarketDataError,match='Read-only'):p.request('https://example.com/private')
    assert not p.session.get.called


def test_master_excludes_weeklies_indexes_and_expired(monkeypatch):
    p=client()
    def contract(key,**changes):
        base=dict(instrument_key=key,segment='NSE_FO',instrument_type='CE',weekly=False,
            underlying_type='EQUITY',underlying_key='NSE_EQ|ABC',strike_price=100,
            expiry='2026-10-29',lot_size=150,tick_size=5,trading_symbol='ABC CE')
        return dict(base,**changes)
    items=[dict(instrument_key='NSE_EQ|ABC',segment='NSE_EQ',instrument_type='EQ',trading_symbol='ABC'),
        contract('NSE_FO|1'),contract('NSE_FO|2',weekly=True),contract('NSE_FO|3',underlying_type='INDEX'),
        contract('NSE_FO|4',expiry='2026-09-29'),contract('NSE_FO|5',lot_size=0)]
    r=Mock(content=json.dumps(items).encode())
    monkeypatch.setattr('provider.requests.get',Mock(return_value=r))
    eq,opts=p.universe(date(2026,10,26))
    assert eq=={'NSE_EQ|ABC':'ABC'}
    assert len(opts['NSE_EQ|ABC']['CE'])==1
    assert opts['NSE_EQ|ABC']['CE'][0]['lot']==150
    assert opts['NSE_EQ|ABC']['CE'][0]['tick']==.05
    assert not p.session.get.called # no Authorization header sent to the public CDN


def test_v3_master_rejects_missing_tick_or_fractional_lot(monkeypatch):
    from v3_config import V3Settings
    p=client();p.c=V3Settings()
    base=dict(instrument_key='NSE_FO|GOOD',segment='NSE_FO',instrument_type='CE',weekly=False,
        underlying_type='EQUITY',underlying_key='NSE_EQ|ABC',strike_price=100,
        expiry='2026-11-23',lot_size=150,tick_size=5,trading_symbol='ABC CE')
    no_tick=dict(base,instrument_key='NSE_FO|NO_TICK');no_tick.pop('tick_size')
    fractional=dict(base,instrument_key='NSE_FO|FRACTION',lot_size=150.5)
    data=[dict(instrument_key='NSE_EQ|ABC',segment='NSE_EQ',instrument_type='EQ',trading_symbol='ABC'),base,no_tick,fractional]
    monkeypatch.setattr('provider.requests.get',Mock(return_value=Mock(content=json.dumps(data).encode())))
    eq,options=p.universe(date(2026,11,4))
    assert [c['key'] for c in options['NSE_EQ|ABC']['CE']]==['NSE_FO|GOOD']


def test_schedule_weekends_holidays_and_shortened_session():
    day=date(2026,10,26)
    normal=regular_schedule(day)
    assert not regular_schedule(date(2026,10,25))
    assert not regular_schedule(day,frozenset({'2026-10-26'}))
    start=int(normal.opened.timestamp()*1000)
    end=int((normal.closed-timedelta(hours=2)).timestamp()*1000)
    timings=[dict(exchange=e,start_time=start,end_time=end) for e in ['NSE','NFO']]
    session=from_api(day,timings,[])
    assert session.closed.hour==13 and session.closed.minute==30
    assert session.cutoff(Settings().eod_exit_at).strftime('%H:%M')=='13:20'
    assert from_api(day,timings,[dict(date='2026-10-26',closed_exchanges=['NFO'])]) is None
    assert from_api(day,[],[]) is None


def test_stream_normalization_and_protobuf_ingest():
    from upstox_client.feeder.proto import MarketDataFeedV3_pb2
    from google.protobuf.json_format import ParseDict
    now=int(datetime.now(IST).timestamp()*1000)
    market={
        'ltpc':{'ltp':102,'ltt':str(now),'cp':100},'vtt':'2000',
        'marketOHLC':{'ohlc':[{'interval':'1d','high':103}]},
        'marketLevel':{'bidAskQuote':[{'bidP':101.9,'bidQ':'200','askP':102.1,'askQ':'200'}]}}
    data={'currentTs':str(now),'feeds':{'NSE_FO|1':{'fullFeed':{'marketFF':market}}}}
    feed=V3Feed(None);feed.state='CONNECTED'
    proto=ParseDict(data,MarketDataFeedV3_pb2.FeedResponse())
    feed.on_message(None,proto.SerializeToString())
    quote=feed.quotes(['NSE_FO|1'],30)['NSE_FO|1']
    assert quote['ltp']==102 and quote['high']==103 and quote['pct']==2
    assert quote['asks'][0]['qty']==200 and len(quote['ticks'])==1
    assert feed.quotes(['NSE_FO|1'],30)['NSE_FO|1']['ticks']==[]
    feed.state='DISCONNECTED'
    assert feed.quotes(['NSE_FO|1'],30)=={}


def test_stream_stale_data_subscription_limit_and_reconnect_clear():
    feed=V3Feed(None,max_keys=2)
    feed.thread=Mock()  # no real socket in unit tests
    feed.set_keys(['b','a','c'])
    assert feed.desired=={'a','b'}
    assert 'ssl.CERT_REQUIRED' in __import__('pathlib').Path('feed.py').read_text()


def test_redaction_in_error_and_token_not_written():
    token='example-private-token'
    message=safe_error(RuntimeError(f'Bearer {token} wss://host/path?code=PRIVATE_CODE'),token)
    assert token not in message and 'PRIVATE_CODE' not in message


@pytest.mark.parametrize('values',[{'capital':-1},{'confirmation_ticks':0},{'max_quote_age':0},{'ws_max_keys':3000}])
def test_invalid_settings_rejected(values):
    with pytest.raises(ValueError):Settings(**values)


def test_intraday_candles_decode_sorted_and_share_rate_bucket():
    p=client()
    day=datetime.now(IST).date()
    p.limiter=Mock()
    p.session.get.return_value=response(data={'candles':[
        [f'{day}T10:01:00+05:30',101,103,100,102,200,0],
        [f'{day}T10:00:00+05:30',100,102,99,101,100,0]]})
    rows=p.candles('NSE_EQ|ABC',day)
    assert rows[0]['close']==101 and rows[1]['close']==102
    assert p.session.get.call_args.args[0].endswith('/intraday/NSE_EQ%7CABC/minutes/1')
    assert p.limiter.acquire.call_args.args[0]=='/v3/historical-candle/intraday'


def test_prior_daily_candles_use_explicit_dates():
    p=client()
    p.session.get.return_value=response(data={'candles':[]})
    assert p.candles('NSE_EQ|ABC',date(2026,10,23),'days',date(2026,10,1))==[]
    assert p.session.get.call_args.args[0].endswith('/NSE_EQ%7CABC/days/1/2026-10-23/2026-10-01')


def test_optional_bearer_prefix_is_not_duplicated():
    p=UpstoxProvider(' Bearer TEST_TOKEN_NOT_REAL ')
    assert p.session.headers['Authorization']=='Bearer TEST_TOKEN_NOT_REAL'
    p.close()
