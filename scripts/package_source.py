"""Package reviewable source and test evidence, excluding secrets, venv and databases."""
from pathlib import Path
import zipfile

root=Path(__file__).resolve().parents[1]
output=root/'artifacts'/'upstox_paper_source.zip'
files=[]
for pattern in ('*.py','*.md','requirements*.txt','pytest.ini','Dockerfile','docker-compose.yml','.env.example','.gitignore','.dockerignore'):
    files.extend(root.glob(pattern))
for directory in ('scripts','tests','examples','.streamlit'):
    files.extend(p for p in (root/directory).rglob('*') if p.is_file() and '__pycache__' not in p.parts
                 and p.name!='secrets.toml' and not p.name.startswith('.env'))
for name in ('validation.md','validation_v2_archive.md','pytest-results.xml'):
    p=root/'artifacts'/name
    if p.exists():files.append(p)
files.extend((root/'artifacts').glob('candle_backtest_*.md'))
files.extend((root/'artifacts').glob('v3_*.json'))
files.extend((root/'artifacts').glob('v3_*.csv'))
output.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(output,'w',zipfile.ZIP_DEFLATED) as archive:
    for path in sorted(set(files)):
        archive.write(path,path.relative_to(root))
print(f'Packaged {len(set(files))} source/evidence files: {output.name} ({output.stat().st_size:,} bytes)')
