#!/usr/bin/env python3
"""Actual local UI seek and reversible-edit exercise on the frozen interview.

This is an agent-operated browser measurement, not human hands-on time. It
restores the temporary edit and never starts inference or imports media.
"""
import json
from pathlib import Path
import subprocess
import time
from datetime import datetime, timezone
from urllib.request import urlopen

ROOT=Path(__file__).resolve().parents[1]
URL='http://127.0.0.1:8765'
PROJECT='bef20b29eb544d18'
SESSION='magic-transcript-editor-ui'

def get_project():
    with urlopen(f'{URL}/api/projects/{PROJECT}',timeout=10) as response:
        return json.load(response)

def main():
    receipt={'started_at':datetime.now(timezone.utc).isoformat(),'project_id':PROJECT,
             'method':'actual agent-browser UI; no API mutations','commands':[], 'checks':{}}
    def run(*args):
        begin=time.monotonic()
        r=subprocess.run(['agent-browser','--session',SESSION,'--json',*args],capture_output=True,text=True,timeout=30)
        entry={'command':args,'elapsed_seconds':time.monotonic()-begin,'exit_code':r.returncode}
        receipt['commands'].append(entry)
        result=json.loads(r.stdout)
        if r.returncode or not result['success']:
            raise RuntimeError(result.get('error') or r.stderr)
        return result['data']
    def evaluate(code):
        return run('eval',code)['result']
    try:
        baseline=get_project()
        assert baseline['media']['sha256']=='e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f'
        assert len(baseline['words'])==4239 and not baseline['cuts']
        receipt['initial_revision']=baseline['revision']
        run('click','[data-word-id="100"]')
        run('wait','--fn','document.getElementById("player").readyState >= 2 && !document.getElementById("player").seeking')
        selected=evaluate('({time:document.getElementById("player").currentTime,word:document.querySelector(`[data-word-id="100"]`).textContent})')
        assert abs(selected['time']-baseline['words'][100]['start'])<.04
        receipt['word_seek']=selected
        receipt['checks']['word_click_seeks_to_source_anchor']=True
        run('click','#play-pause')
        run('wait','--fn',f'document.getElementById("player").currentTime > {selected["time"]+.5}')
        playback=evaluate('({time:document.getElementById("player").currentTime,paused:document.getElementById("player").paused})')
        assert not playback['paused']
        run('click','#play-pause')
        receipt['playback']=playback
        receipt['checks']['play_control_advances_actual_interview']=True
        run('click','[data-word-id="64"]')
        for _ in range(7): run('press','Shift+ArrowRight')
        assert evaluate('document.querySelectorAll(".word.selected").length')==8
        run('click','#cut-selection')
        run('wait','--fn','document.querySelectorAll(".word.cut").length === 8')
        cut=get_project()
        assert abs(cut['duration']-1796.8)<.04 and len(cut['cuts'])==1
        receipt['temporary_cut']={'revision':cut['revision'],'duration':cut['duration'],'cuts':cut['cuts']}
        receipt['checks']['word_selection_strikes_and_cuts_media']=True
        for action,expected in [('undo',0),('redo',8),('undo',0)]:
            run('click',f'button[aria-label="{action.title()}"]')
            run('wait','--fn',f'document.querySelectorAll(".word.cut").length === {expected}')
            restored=get_project()
            assert bool(restored['cuts'])==bool(expected)
        assert restored['duration']==baseline['duration'] and not restored['cuts']
        assert [w['text'] for w in restored['words']]==[w['text'] for w in baseline['words']]
        receipt['final_revision']=restored['revision']
        receipt['checks']['undo_redo_undo_restores_exact_media_and_text']=True
        receipt['page_errors']=run('errors')
        assert not receipt['page_errors'].get('errors')
        receipt['passed']=True
    except Exception as error:
        receipt['passed']=False
        receipt['error']=str(error)
        raise
    finally:
        receipt['finished_at']=datetime.now(timezone.utc).isoformat()
        (ROOT/'evidence/interview-ui-seek-restore.json').write_text(json.dumps(receipt,indent=2)+'\n')
        print(json.dumps({k:v for k,v in receipt.items() if k!='commands'},indent=2))

if __name__=='__main__': main()
