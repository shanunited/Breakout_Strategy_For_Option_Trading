"""Native Streamlit UI tests use isolated explicitly synthetic data."""
from dataclasses import replace
from pathlib import Path
from streamlit.testing.v1 import AppTest
import v3_config
from v3_worker import replay
from scripts.generate_v3_replay import generate


def test_v3_empty_live_ui_never_reads_synthetic_as_market_data(tmp_path,monkeypatch):
    cfg=replace(v3_config.V3_DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',cfg)
    replay(generate(tmp_path/'fixture.jsonl'),cfg)
    at=AppTest.from_file(Path('v3_dashboard.py').resolve(),default_timeout=45).run()
    assert not at.exception
    assert not at.dataframe and not at.metric
    assert at.segmented_control(key='v3_source').value=='Live Upstox'


def test_v3_synthetic_ui_all_views_and_timeline(tmp_path,monkeypatch):
    cfg=replace(v3_config.V3_DEFAULTS,data_dir=tmp_path)
    monkeypatch.setattr(v3_config,'V3_DEFAULTS',cfg)
    replay(generate(tmp_path/'fixture.jsonl'),cfg)
    at=AppTest.from_file(Path('v3_dashboard.py').resolve(),default_timeout=45).run()
    at.segmented_control(key='v3_source').set_value('Synthetic replay').run()
    assert not at.exception
    assert at.warning and 'SYNTHETIC' in at.warning[0].value
    assert next(m for m in at.metric if m.label=='Gross daily purchases').value=='₹550,000.00'
    for view in ['Positions','Analytics','Timeline','History','Scanner']:
        at.segmented_control(key='v3_view').set_value(view).run()
        assert not at.exception
