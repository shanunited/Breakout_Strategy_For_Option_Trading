"""Consistent online SQLite backup, including committed WAL transactions."""
import argparse
from pathlib import Path
import sqlite3

parser=argparse.ArgumentParser()
parser.add_argument('database',type=Path)
parser.add_argument('destination',type=Path)
args=parser.parse_args()
if args.database.resolve()==args.destination.resolve() or args.destination.exists():
    parser.error('Destination must be a different, new file')
args.destination.parent.mkdir(parents=True,exist_ok=True)
source=sqlite3.connect(args.database.resolve().as_uri()+'?mode=ro',uri=True)
destination=sqlite3.connect(args.destination)
try:
    source.backup(destination)
    print(f'Backed up database to {args.destination}')
finally:
    destination.close()
    source.close()
