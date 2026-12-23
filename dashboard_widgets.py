"""Small native Streamlit components shared by the three dashboard pages."""
import json
import pandas as pd
import streamlit as st

from dashboard_data import compact_trades, money, number, trade_status


def table(records, label):
    st.dataframe(pd.DataFrame(records), hide_index=True, width='stretch', alt=label)


def download(records, name, key):
    st.download_button('Download CSV', pd.DataFrame(records).to_csv(index=False).encode('utf-8-sig'), name,
                       mime='text/csv', key=key)


def json_download(data, name, key):
    st.download_button('Download JSON', json.dumps(data, default=str, indent=2), name,
                       mime='application/json', key=key)


def filters(trades, prefix):
    stocks=sorted({t['symbol'] for t in trades})
    with st.container(horizontal=True):
        stock=st.selectbox('Stock', ['All stocks']+stocks, key=prefix+'_stock')
        status=st.selectbox('Trade status', ['All trades','Completed','Open','Unresolved'], key=prefix+'_status')
        term=st.text_input('Search trades', placeholder='Stock or entry / exit reason', key=prefix+'_search').strip().lower()
    selected=[t for t in trades if (stock=='All stocks' or t['symbol']==stock) and
              (status=='All trades' or trade_status(t)==status)]
    if term:
        selected=[t for t in selected if any(term in str(v).lower() for v in compact_trades([t])[0].values())]
    return selected


def compact_table(trades):
    records=compact_trades(trades)
    df=pd.DataFrame(records, columns=['Stock','Entry','Entry Reason','Exit','Exit Reason','Net P&L'])
    for col in ['Entry','Net P&L']:
        df[col]=[float(n) if (n:=number(str(v).replace('₹','').replace(',',''))) is not None else None for v in df[col]]
    light=st.context.theme.type=='light'
    gain,loss=('#15803d','#b91c1c') if light else ('#34d399','#f87171')
    def color(value):
        raw=str(value).replace('₹','').replace(',','')
        n=number(raw)
        return f'color: {gain}; font-weight: 600' if n is not None and n>0 else f'color: {loss}; font-weight: 600' if n is not None and n<0 else ''
    styled=df.style.format(lambda v:money(v),subset=['Entry','Net P&L'],na_rep='Not available').map(color,subset=['Net P&L'])
    st.dataframe(styled, hide_index=True, width='stretch',
                 column_config={'Stock':st.column_config.TextColumn(width='small'),
                                'Entry':st.column_config.NumberColumn(width='small'),
                                'Exit':st.column_config.TextColumn(width='small')},
                 alt='Stock, buy premium, entry reason, sell premium, exit reason and realized net profit or loss')
    if not records:st.caption('No trades match this selection.')


def incomplete_warning(stats):
    if stats['unknown']:
        st.warning(f"{stats['unknown']} unresolved trade(s) or valuation(s). Complete daily P&L is unavailable; realized P&L includes completed trades only.")
    elif stats['open_count']:
        st.info(f"{stats['open_count']} paper trade(s) still open. Realized P&L includes completed trades only.")
