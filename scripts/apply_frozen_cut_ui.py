#!/usr/bin/env python3
"""Apply the frozen word-snapped benchmark through visible UI controls.

Uses the first actual 4239-word recognition baseline. Keeps the prebuild target
intact and records its exact whole-word adjustment, including editorial limits.
"""
import json,subprocess,time
from datetime import datetime,timezone
from pathlib import Path
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
PROJECT='bef20b29eb544d18'
URL='http://127.0.0.1:8765'
SESSION='magic-transcript-editor-ui'

def get():
    with urlopen(f'{URL}/api/projects/{PROJECT}',timeout=15) as response:return json.load(response)

def main():
    receipt={'started_at':datetime.now(timezone.utc).isoformat(),'method':'actual agent-browser controls; no API mutations',
             'project_id':PROJECT,'commands':[],'adjustments':[],
             'editorial_status':'Frozen rough target. Word-snapped endpoints are not human-auditioned or editorially accepted.'}
    def run(*args):
        start=time.monotonic()
        r=subprocess.run(['agent-browser','--session',SESSION,'--json',*args],capture_output=True,text=True,timeout=30)
        d=json.loads(r.stdout)
        receipt['commands'].append({'command':args,'seconds':time.monotonic()-start,'exit':r.returncode})
        if r.returncode or not d['success']:raise RuntimeError(d.get('error')or r.stderr)
        return d['data']
    try:
        baseline=get();assert len(baseline['words'])==4239 and not baseline['cuts']
        expected=0
        for a,b,first,last in [(10,12.5,25,30),(122.5,600,272,1426),(690,1200,1616,2894),(1290,1800,3103,4238)]:
            run('click',f'[data-word-id="{first}"]')
            # Keyboard extension exercises the actual word handler. The CLI's
            # separate mouse command does not retain a held Shift modifier.
            run('focus',f'[data-word-id="{last-1}"]')
            run('press','Shift+ArrowRight')
            count=last-first+1
            assert run('eval','document.querySelectorAll(".word.selected").length')['result']==count
            run('click','#cut-selection');expected+=count
            run('wait','--fn',f'document.querySelectorAll(".word.cut").length === {expected}')
            current=get();cut=current['cuts'][-1]
            receipt['adjustments'].append({'planned_cut':[a,b],'word_ids':[first,last],
                                            'actual_cut':[cut['start'],cut['end']],'revision':current['revision']})
        assert abs(current['duration']-300.16)<.01
        receipt.update(final_revision=current['revision'],duration=current['duration'],deviation_from_300_seconds=current['duration']-300,
                       ranges=current['ranges'],retained_words=sum(not w['cut']for w in current['words']),passed=True)
    except Exception as error:
        receipt.update(passed=False,error=str(error));raise
    finally:
        receipt['finished_at']=datetime.now(timezone.utc).isoformat()
        (ROOT/'evidence/frozen-cut-ui.json').write_text(json.dumps(receipt,indent=2)+'\n')
        print(json.dumps({k:v for k,v in receipt.items()if k!='commands'},indent=2))

if __name__=='__main__':main()
