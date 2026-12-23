"""Recorded peak exposure: overlap, overnight carry and quarantined references."""
from decimal import Decimal
import sqlite3

from dashboard_data import peak_capital


def ledger(tmp_path, records):
    path=tmp_path/'exposure.sqlite3'
    db=sqlite3.connect(path)
    db.execute('CREATE TABLE trades(day,entry_at,exit_at,quarantined_at,entry_price,qty)')
    db.executemany('INSERT INTO trades VALUES(?,?,?,?,?,?)',records)
    db.commit();db.close()
    return path


def test_peak_counts_overlapping_positions_and_simultaneous_entry_before_exit(tmp_path):
    path=ledger(tmp_path,[
        ('2026-12-21','2026-12-21T09:30:00+05:30','2026-12-21T10:00:00+05:30',None,'100',10),
        ('2026-12-21','2026-12-21T09:45:00+05:30','2026-12-21T10:30:00+05:30',None,'200',10),
        ('2026-12-21','2026-12-21T10:00:00+05:30','2026-12-21T11:00:00+05:30',None,'50',10),
    ])
    assert peak_capital(path,'2026-12-21')==Decimal('3500')


def test_carryover_and_quarantine_end_exposure_without_creating_an_exit(tmp_path):
    path=ledger(tmp_path,[
        ('2026-12-18','2026-12-18T14:00:00+05:30',None,'2026-12-21T09:00:00+05:30','100',10),
        ('2026-12-21','2026-12-21T09:30:00+05:30','2026-12-21T10:00:00+05:30',None,'50',10),
    ])
    assert peak_capital(path,'2026-12-21')==Decimal('1000')
    assert peak_capital(path,'2026-12-22')==0


def test_missing_and_invalid_economics_remain_unavailable(tmp_path):
    assert peak_capital(tmp_path/'missing.sqlite3','2026-12-21') is None
    path=ledger(tmp_path,[('2026-12-21','2026-12-21T09:30:00',None,None,'100',10)])
    assert peak_capital(path,'2026-12-21') is None
