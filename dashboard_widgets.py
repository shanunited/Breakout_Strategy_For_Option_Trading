"""Small native Streamlit components shared by the three dashboard pages."""
from contextlib import closing
from datetime import datetime
import json
import pandas as pd
import streamlit as st

from dashboard_data import compact_trades, money, number, trade_status

# Presentation only: colours, spacing and card styling on top of native Streamlit elements.
STYLE = """
<style>
:root{--mr-surface:#0E1626;--mr-surface-2:#121C30;--mr-border:#1E2A40;--mr-border-hi:#2C3D5C;
  --mr-muted:#8A98B0;--mr-accent:#5B8DEF;--mr-accent-2:#22D3EE;--mr-green:#34D399;--mr-red:#F87171;--mr-amber:#FBBF24}
[data-testid="stAppViewContainer"]{
  background:radial-gradient(1100px 520px at 85% -10%,rgba(91,141,239,.13),transparent 60%),
             radial-gradient(900px 480px at -10% 110%,rgba(34,211,238,.07),transparent 60%),#070B14}
[data-testid="stHeader"]{background:transparent}
[data-testid="stMainBlockContainer"]{max-width:1240px}
/* Page hero */
.st-key-page_hero{position:relative;overflow:hidden;padding:1.4rem 1.6rem 1.2rem;border:1px solid var(--mr-border);
  border-radius:16px;background:linear-gradient(135deg,rgba(91,141,239,.16),rgba(14,22,38,.85) 45%,rgba(34,211,238,.06));
  box-shadow:0 10px 30px -18px rgba(0,0,0,.8)}
.st-key-page_hero::after{content:"";position:absolute;inset:0 0 auto 0;height:2px;
  background:linear-gradient(90deg,var(--mr-accent),var(--mr-accent-2),transparent)}
.st-key-page_hero h1{padding:0 0 .15rem;letter-spacing:-.02em;
  background:linear-gradient(90deg,#F3F7FF,#AFC6F5);-webkit-background-clip:text;background-clip:text;color:transparent}
.st-key-page_hero [data-testid="stCaptionContainer"]{opacity:1}
.st-key-page_hero [data-testid="stCaptionContainer"] p{color:#B4C1D6;font-size:.95rem}
/* KPI cards */
[data-testid="stMetric"]{background:linear-gradient(180deg,var(--mr-surface-2),var(--mr-surface));
  border:1px solid var(--mr-border)!important;border-radius:14px;padding:1rem 1.15rem!important;
  box-shadow:0 8px 24px -16px rgba(0,0,0,.9);transition:border-color .15s ease,transform .15s ease}
[data-testid="stMetric"]:hover{border-color:var(--mr-border-hi)!important;transform:translateY(-1px)}
[data-testid="stMetricLabel"] p{text-transform:uppercase;letter-spacing:.07em;font-size:.72rem!important;
  font-weight:600;color:var(--mr-muted)}
[data-testid="stMetricValue"]{font-variant-numeric:tabular-nums;font-weight:650;letter-spacing:-.01em}
/* KPI entrance: cards rise in left to right, one after another */
[data-testid="stColumn"] [data-testid="stMetric"]{animation:mr-rise .55s cubic-bezier(.2,.7,.2,1) both}
[data-testid="stColumn"]:nth-child(2) [data-testid="stMetric"]{animation-delay:.18s}
[data-testid="stColumn"]:nth-child(3) [data-testid="stMetric"]{animation-delay:.36s}
[data-testid="stColumn"]:nth-child(4) [data-testid="stMetric"]{animation-delay:.54s}
@keyframes mr-rise{from{opacity:0;transform:translateX(-18px) translateY(6px)}to{opacity:1;transform:none}}
.mr-counting [data-testid="stMarkdownContainer"]{display:none}
.mr-count{display:block;white-space:nowrap}
@media (prefers-reduced-motion:reduce){[data-testid="stMetric"]{animation:none!important}}
.st-key-pnl_positive [data-testid="stMetricValue"]{color:var(--mr-green)}
.st-key-pnl_negative [data-testid="stMetricValue"]{color:var(--mr-red)}
.st-key-pnl_positive [data-testid="stMetric"]{box-shadow:inset 3px 0 0 var(--mr-green),0 8px 24px -16px rgba(0,0,0,.9)}
.st-key-pnl_negative [data-testid="stMetric"]{box-shadow:inset 3px 0 0 var(--mr-red),0 8px 24px -16px rgba(0,0,0,.9)}
/* Filter bar */
[class*="st-key-filter_bar"]{padding:.8rem 1rem .2rem;border:1px solid var(--mr-border);border-radius:14px;background:rgba(14,22,38,.6)}
/* Tables, expanders, alerts */
[data-testid="stDataFrame"]{border-radius:12px;overflow:hidden;box-shadow:0 8px 24px -18px rgba(0,0,0,.9)}
[data-testid="stExpander"] details{background:rgba(14,22,38,.7);border-color:var(--mr-border);border-radius:14px}
[data-testid="stExpander"] summary{padding-top:.85rem;padding-bottom:.85rem}
[data-testid="stExpander"] summary p{font-weight:600;font-size:1rem}
[data-testid="stExpander"] details[open] summary{border-bottom:1px solid var(--mr-border)}
[data-testid="stAlertContainer"]{border-radius:12px}
[data-testid="stDownloadButton"] button{border-radius:999px}
[data-testid="stCaptionContainer"]{font-variant-numeric:tabular-nums}
/* Sidebar */
[data-testid="stSidebarHeader"] [data-testid="stSidebarLogo"]{height:2.5rem;max-width:15rem}
.mr-status{margin-top:.6rem;padding:.75rem .85rem;border:1px solid var(--mr-border);border-radius:12px;
  background:rgba(17,26,43,.7);font-size:.8rem;color:var(--mr-muted);line-height:1.5}
.mr-status .mr-row{display:flex;align-items:center;gap:.5rem;color:#E6EDF7;font-weight:600;font-size:.85rem}
.mr-dot{width:8px;height:8px;border-radius:50%;flex:none}
.mr-dot.ok{background:var(--mr-green);box-shadow:0 0 0 4px rgba(52,211,153,.15);animation:mr-pulse 2s infinite}
.mr-dot.warn{background:var(--mr-amber);box-shadow:0 0 0 4px rgba(251,191,36,.12)}
.mr-dot.off{background:#56637A}
@keyframes mr-pulse{50%{box-shadow:0 0 0 7px rgba(52,211,153,0)}}
[data-testid="stLayoutWrapper"]:has(> .st-key-mr_scripts),.st-key-mr_scripts{display:none}
.mr-foot{margin-top:.75rem;font-size:.72rem;color:#5F6D86;line-height:1.5}
</style>
"""


# Count-up for KPI values. Runs once per browser tab and watches the page, so it also
# animates when a value changes (new date or scenario) but not on unchanged auto-refreshes.
# It draws a temporary overlay and never edits Streamlit's own text.
COUNT_UP = """
<script>
(() => {
  if (window.__mrCountUp) return; window.__mrCountUp = true;
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const RE = /^(-?)(₹?)([\\d,]*\\.?\\d+)(%?)$/;
  const fmt = (n, d) => n.toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
  function animate(box, text, delay) {
    const m = text.match(RE); if (!m || reduce) return;
    const [, sign, cur, digits, pct] = m;
    const target = parseFloat(digits.replace(/,/g, '')); if (!isFinite(target)) return;
    const d = (digits.split('.')[1] || '').length, from = target * 0.7, token = {};
    box.__mrToken = token;
    let span = box.querySelector(':scope > .mr-count');
    if (!span) { span = document.createElement('span'); span.className = 'mr-count'; box.appendChild(span); }
    const show = v => { span.textContent = sign + cur + fmt(v, d) + pct; };
    show(from); box.classList.add('mr-counting');
    const t0 = performance.now() + delay, dur = 1100;
    const step = now => {
      if (box.__mrToken !== token) return;
      const k = Math.min(1, Math.max(0, (now - t0) / dur)), e = 1 - Math.pow(1 - k, 3);
      const v = from + (target - from) * e;
      show(d ? v : Math.round(v));
      if (k < 1) requestAnimationFrame(step);
      else { box.classList.remove('mr-counting'); span.remove(); }
    };
    requestAnimationFrame(step);
  }
  function scan() {
    document.querySelectorAll('[data-testid="stMetricValue"]').forEach(box => {
      const p = box.querySelector('[data-testid="stMarkdownContainer"]');
      const text = p ? p.textContent.trim() : '';
      if (box.__mrLast === text) return;
      const first = box.__mrLast === undefined; box.__mrLast = text;
      const col = box.closest('[data-testid="stColumn"]');
      const idx = col ? Array.prototype.indexOf.call(col.parentElement.children, col) : 0;
      animate(box, text, (first ? 150 : 0) + idx * 180);
    });
  }
  let queued = false;
  new MutationObserver(() => { if (!queued) { queued = true; requestAnimationFrame(() => { queued = false; scan(); }); } })
    .observe(document.body, {childList: true, subtree: true, characterData: true});
  scan();
})();
</script>
"""


_MARK = ('<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#5B8DEF"/>'
         '<stop offset="1" stop-color="#22D3EE"/></linearGradient></defs>'
         '<rect width="40" height="40" rx="11" fill="url(#g)"/>'
         '<path d="M9 27l7-7 5 4 9-11" fill="none" stroke="#06101F" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>'
         '<path d="M25 13h5v5" fill="none" stroke="#06101F" stroke-width="3.2" stroke-linecap="round" stroke-linejoin="round"/>')
LOGO = ('<svg xmlns="http://www.w3.org/2000/svg" width="232" height="40" viewBox="0 0 232 40">'+_MARK+
        '<text x="52" y="19" font-family="Segoe UI,Inter,Helvetica,Arial,sans-serif" font-size="16" font-weight="700" fill="#EEF3FB">Momentum Retest</text>'
        '<text x="52" y="34" font-family="Segoe UI,Inter,Helvetica,Arial,sans-serif" font-size="10.5" font-weight="600" letter-spacing="1.4" fill="#8A98B0">OPTIONS · PAPER TRADING</text></svg>')
ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40" viewBox="0 0 40 40">'+_MARK+'</svg>'


def apply_theme():
    st.logo(LOGO, size='large', icon_image=ICON)
    st.html(STYLE)
    with st.container(key='mr_scripts'):
        st.html(COUNT_UP, unsafe_allow_javascript=True)


def _heartbeat(path):
    """Latest worker heartbeat row, read-only; None when no ledger exists yet."""
    from pathlib import Path
    from v3_store import reader
    if not Path(path).exists():return None
    try:
        with closing(reader(path)) as db:
            row=db.execute('SELECT * FROM heartbeat WHERE id=1').fetchone()
        return dict(row) if row else None
    except Exception:
        return None


def sidebar_brand(path, tz):
    """Brand block plus the recorded worker heartbeat; it reports only what the ledger says."""
    hb=_heartbeat(path) or {}
    try:age=(datetime.now(tz)-datetime.fromisoformat(hb['timestamp'])).total_seconds()
    except (KeyError,TypeError,ValueError):age=None
    if age is None:dot,label,detail='off','Worker not started','No heartbeat recorded yet'
    elif age<=90:dot,label,detail='ok','Worker running',f"{hb.get('state','')} · updated {int(age)}s ago"
    else:
        stamp=datetime.fromisoformat(hb['timestamp']).astimezone(tz)
        dot,label,detail='warn','Worker idle',f"Last heartbeat {stamp:%d %b %H:%M} IST"
    now=datetime.now(tz)
    st.html(f"""
<div class="mr-status"><div class="mr-row"><span class="mr-dot {dot}"></span>{label}</div>{detail}</div>
<div class="mr-foot">{now:%a %d %b %Y · %H:%M} IST<br>Read-only view. No broker orders can be placed from this dashboard.</div>
""")


def page_header(title, caption, badge=None, badge_icon=None, badge_color='blue'):
    with st.container(key='page_hero'):
        st.title(title)
        if badge:st.badge(badge, icon=badge_icon, color=badge_color)
        st.caption(caption)


def pnl_metric(label, value, display):
    """A metric card tinted green/red by the sign of a numeric P&L value."""
    n=number(value) if value is not None else None
    key='pnl_positive' if n is not None and n>0 else 'pnl_negative' if n is not None and n<0 else 'pnl_flat'
    with st.container(key=key):
        st.metric(label, display, border=True)


GREEN='color: #34d399; font-weight: 600'
RED='color: #f87171; font-weight: 600'
NAME_COLUMNS=('Stock','symbol')
NET_COLUMNS=('Net P&L','net_pnl','Net','net','realized','estimated_daily_net')
PNL_NAMES={'net','realized','unrealized','gross_net','estimated_daily_net','net_unrealized','gross_unrealized'}


def is_pnl(column):
    name=str(column).lower()
    return 'pnl' in name or 'p&l' in name or name in PNL_NAMES


def sign_color(value):
    n=number(str(value).replace('₹','').replace(',','')) if value is not None else None
    return GREEN if n is not None and n>0 else RED if n is not None and n<0 else ''


def pnl_style(df):
    """Green/red P&L values, and stock names tinted by that row's net P&L. Display only."""
    pnl=[c for c in df.columns if is_pnl(c)]
    net=next((c for c in NET_COLUMNS if c in df.columns), pnl[0] if pnl else None)
    names=[c for c in NAME_COLUMNS if c in df.columns]
    if not pnl:return None
    styled=df.style.map(sign_color, subset=pnl)
    if net is not None and names:
        styled=styled.apply(lambda row:[sign_color(row[net]) if c in names else '' for c in row.index], axis=1, subset=names+[net])
    return styled


def table(records, label):
    df=pd.DataFrame(records)
    styled=pnl_style(df) if not df.empty else None
    if styled is not None:styled=styled.format(na_rep='', precision=2)
    st.dataframe(df if styled is None else styled, hide_index=True, width='stretch', alt=label)


def download(records, name, key):
    st.download_button('Download CSV', pd.DataFrame(records).to_csv(index=False).encode('utf-8-sig'), name,
                       mime='text/csv', key=key)


def json_download(data, name, key):
    st.download_button('Download JSON', json.dumps(data, default=str, indent=2), name,
                       mime='application/json', key=key)


def filters(trades, prefix):
    stocks=sorted({t['symbol'] for t in trades})
    with st.container(horizontal=True, key='filter_bar_trades'):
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
    styled=pnl_style(df).format(lambda v:money(v),subset=['Entry','Net P&L'],na_rep='Not available')
    st.dataframe(styled, hide_index=True, width='stretch',
                 column_config={'Stock':st.column_config.TextColumn(width='medium'),
                                'Entry':st.column_config.NumberColumn(width='small'),
                                'Entry Reason':st.column_config.TextColumn(width='medium'),
                                'Exit':st.column_config.TextColumn(width='small'),
                                'Exit Reason':st.column_config.TextColumn(width='medium'),
                                'Net P&L':st.column_config.NumberColumn(width='small')},
                 alt='Stock, buy premium, entry reason, sell premium, exit reason and realized net profit or loss')
    if not records:st.caption('No trades match this selection.')


def incomplete_warning(stats):
    if stats['unknown']:
        st.warning(f"{stats['unknown']} unresolved trade(s) or valuation(s). Complete daily P&L is unavailable; realized P&L includes completed trades only.")
    elif stats['open_count']:
        st.info(f"{stats['open_count']} paper trade(s) still open. Realized P&L includes completed trades only.")
