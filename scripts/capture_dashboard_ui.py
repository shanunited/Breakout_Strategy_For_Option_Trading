"""Browser acceptance and screenshots. Dev-only: pip install playwright.

Uses an already installed Edge/Chrome, not a runtime dashboard dependency.
"""
import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright, expect


def select(page,index,value):
    page.get_by_role('combobox').nth(index).click()
    page.get_by_role('option',name=value,exact=True).click()


def ready(page,heading,metrics):
    page.get_by_role('heading',name=heading,exact=True).wait_for(timeout=60000)
    if metrics:
        expect(page.get_by_test_id('stMetric')).to_have_count(metrics,timeout=60000)
    else:
        page.get_by_text('G. Archive and Downloads',exact=True).wait_for(timeout=60000)
    expect(page.get_by_test_id('stException')).to_have_count(0)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--url',default='https://momentum.abhijeetgosavi.in')
    parser.add_argument('--day',default='2026-11-09')
    parser.add_argument('--output',type=Path,default=Path('artifacts/dashboard_redesign_2026-11-10'))
    args=parser.parse_args();args.output.mkdir(parents=True,exist_ok=True)
    candidates=[Path(r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'),
                Path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')]
    executable=next(str(p) for p in candidates if p.exists())
    evidence={'url':args.url,'day':args.day,'screenshots':[],'desktop_mobile_no_page_overflow':True}
    with sync_playwright() as p:
        browser=p.chromium.launch(executable_path=executable,headless=True)
        for device,width,height in [('desktop',1440,1050),('mobile',390,844)]:
            context=browser.new_context(viewport={'width':width,'height':height},device_scale_factor=1,
                                        color_scheme='dark',accept_downloads=True)
            page=context.new_page()
            page.goto(args.url,wait_until='domcontentloaded');ready(page,'Overview',3)
            select(page,0,args.day)
            expect(page.get_by_test_id('stMetric').first).not_to_contain_text('Not available',timeout=60000)
            expect(page.get_by_test_id('stDataFrame')).to_have_count(1)
            if device=='desktop':
                nav=page.get_by_test_id('stSidebarNav').get_by_role('link').all_text_contents()
                assert len(nav)==3 and all(any(name in item for item in nav) for name in ['Overview','Backtest Results','Detailed Report'])
                evidence['navigation']=nav
            for slug,route,heading,metrics in [('overview','','Overview',3),
                    ('backtest-results','/daily-backtests','Historical Strategy Results',4),
                    ('detailed-report','/detailed-report','Detailed Report',0)]:
                if route:
                    page.goto(args.url+route,wait_until='domcontentloaded');ready(page,heading,metrics)
                if slug=='detailed-report':select(page,1,args.day)
                # Wait for the script to finish rendering, beyond its early title.
                page.get_by_test_id('stApp').wait_for();page.wait_for_timeout(1500)
                page.get_by_test_id('stStatusWidget').wait_for(state='hidden',timeout=90000)
                assert not page.get_by_test_id('stException').count()
                no_overflow=page.evaluate('document.documentElement.scrollWidth <= window.innerWidth + 1')
                assert no_overflow,(device,slug,'Page overflows viewport')
                filename=f'{slug}-{device}.png'
                page.screenshot(path=str(args.output/filename),full_page=True)
                evidence['screenshots'].append(filename)
                if slug=='detailed-report' and device=='desktop':
                    page.get_by_text('G. Archive and Downloads',exact=True).click()
                    for label,ext in [('Download CSV','csv'),('Download JSON','json')]:
                        button=page.locator('button:visible').filter(has_text=label).first
                        with page.expect_download(timeout=30000) as info:button.click()
                        saved=info.value
                        saved.save_as(str(args.output/('verified-export.'+ext)))
                    exported=json.loads((args.output/'verified-export.json').read_text())
                    assert exported['trading_mode']=='LIVE_MARKET_PAPER' and exported['trades']
                    evidence['csv_json_downloads_verified']=True
            context.close()
        browser.close()
    (args.output/'browser_validation.json').write_text(json.dumps(evidence,indent=2),encoding='utf-8')
    print(json.dumps(evidence),flush=True)


if __name__=='__main__':main()
