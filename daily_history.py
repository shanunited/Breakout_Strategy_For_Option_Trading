"""Read-only daily history catalogue shared by UI and after-close recorder."""
from datetime import date
import json
from pathlib import Path


def read_result(path):
    value = json.loads(Path(path).read_text(encoding='utf-8'))
    date.fromisoformat(value['day'])
    if (value.get('result_type') != 'HISTORICAL_CANDLE_MODEL'
            or value.get('strategy') != 'V3_RETEST_TRAIL_5_PERCENT'
            or value.get('synthetic_prices') is not False
            or value.get('verified_execution') is not False):
        raise ValueError('Expected a labelled V3 real-candle historical model')
    return value


def complete(value):
    return (value.get('stocks_with_data') == value.get('universe')
            and value.get('universe', 0) > 0
            and not any(value.get('download_errors', {}).values())
            and bool(value.get('scenarios'))
            and all(s['unresolved'] == 0 for s in value['scenarios'].values()))


def catalogue(root):
    records, errors = [], []
    for path in sorted(Path(root).glob('*/1m/results.json'), reverse=True):
        try:
            summary_path = path.with_name('summary.json')
            value = read_result(summary_path if summary_path.exists() else path)
            if path.parent.parent.name != value['day']:
                raise ValueError('History folder and session date disagree')
            records.append({k: v for k, v in value.items()
                            if k not in ['events', 'trades', 'eligibility', 'coverage', 'configuration']})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f'{path.parent.parent.name}: {type(exc).__name__}')
    return records, errors
