#!/usr/bin/env python3
"""Native controls own Space/Delete/C in an explicitly synthetic join project."""
import argparse
from datetime import datetime,timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from magic_transcript_editor import domain,media


def utc():return datetime.now(timezone.utc).isoformat()
def sha(path):return media.sha256_file(path)


def main():
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args();out=args.output.resolve()
    if out.exists():raise RuntimeError('Use a new evidence directory.')
    out.mkdir(parents=True)
    profile=out/'browser-profile';config=out/'browser-config.json';config.write_text('{"plugins":[],"headed":false}\n')
    origin='http://127.0.0.1:8765';session='mte-native-media-keys'
    spec=importlib.util.spec_from_file_location('owned_browser_helper',ROOT/'scripts/verify_edit_playback.py')
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    protected=ROOT/'data/projects/bef20b29eb544d18/project.json'
    receipt={'started_at':utc(),'script_sha256':sha(Path(__file__)),'commands':[],'checks':{},
             'synthetic':True,'recognition_run':False,'protected_project_sha256_before':sha(protected),
             'scope':'Normal portable file input, owned synthetic cut/preview, native focus and keys; no production/server/original-project mutation.'}
    launched=False;recording=False;instrumented=False
    env={**os.environ,'AGENT_BROWSER_PLUGINS':'[]','AGENT_BROWSER_RESTORE_SAVE':'never'}

    def browser(*args):
        command=[shutil.which('agent-browser'),'--session',session,'--namespace',session,'--json','--config',str(config),
                 '--profile',str(profile),'--executable-path',shutil.which('chromium') or shutil.which('chromium-browser'),*map(str,args)]
        run=subprocess.run(command,capture_output=True,text=True,timeout=45,env=env)
        receipt['commands'].append({'at':utc(),'arguments':list(map(str,args)),'returncode':run.returncode})
        if run.returncode:raise RuntimeError((run.stderr or run.stdout)[-2500:])
        result=json.loads(run.stdout)
        if not result.get('success'):raise RuntimeError(str(result.get('error')))
        return result.get('data',{})

    def ev(code):return browser('eval',code).get('result')
    def wait(code,seconds=30):
        until=time.monotonic()+seconds
        while time.monotonic()<until:
            if ev(code):return
            time.sleep(.1)
        raise RuntimeError('Native condition timed out: '+code)
    def get(project):return json.load(urlopen(origin+'/api/projects/'+project,timeout=10))
    def state():return ev('({main:{source:player.currentTime,paused:player.paused},join:{source:document.getElementById("join-player").currentTime,paused:document.getElementById("join-player").paused},focus:{id:document.activeElement.id,tag:document.activeElement.tagName},dialogOpen:document.getElementById("edit-dialog").open})')

    try:
        source=ROOT/'evidence/native-fractional-one-frame-final/synthetic-5994.mp4'
        if sha(source)!='6093d9ee5e2d06ebd87a1e02ca80482d1df7f119e973a6dc3017201e712da60f':raise RuntimeError('Generated source differs from its retained receipt.')
        metadata=media.probe_media(source);metadata['file']='media/source.mp4'
        saved=domain.new_project('nativekeys','Synthetic native media keyboard regression',metadata)
        saved=domain.set_transcript(saved,[{'text':label,'start':start,'end':end} for label,start,end in
                                          [('KEY_TEST_BEGIN',.1,.4),('KEY_TEST_CUT',.8,1.1),('KEY_TEST_AFTER',1.4,1.7),('KEY_TEST_END',2.1,2.4)]],
                                    {'model':'synthetic keyboard test markers; no recognition','speaker_method':'unassigned synthetic markers'})
        saved['edits']['speakers']={'s1':'Unassigned'};domain.validate_project(saved)
        content=json.dumps(saved).encode();portable=out/'synthetic-keyboard.mhte'
        with zipfile.ZipFile(portable,'w',compression=zipfile.ZIP_STORED) as archive:
            archive.writestr('project.json',content);archive.write(source,'media/source.mp4')
            archive.writestr('checksums.json',json.dumps({'project.json':hashlib.sha256(content).hexdigest(),'media/source.mp4':metadata['sha256']}))
            archive.writestr('ATTRIBUTION.txt','Generated coded-frame video and sine, CC0-1.0. Synthetic unassigned test markers, not speech recognition.\n')
        receipt.update(source_sha256=metadata['sha256'],portable_sha256=sha(portable))
        receipt['served_app_sha256']=hashlib.sha256(urlopen(origin+'/static/app.js',timeout=10).read()).hexdigest()
        browser('open',origin);launched=True;browser('set','viewport','1440','1000')
        wait('!document.getElementById("import-media").disabled');browser('snapshot','-i')
        receipt['owned_browser_processes']=helper.owned_processes(profile)
        if not receipt['owned_browser_processes']:raise RuntimeError('Owned browser profile was not established.')
        browser('upload','#project-input',portable)
        wait('!document.getElementById("editor").hidden && player.readyState>=2 && !player.seeking')
        identity=ev('({id:new URL(location.href).searchParams.get("project"),title:document.getElementById("project-title").textContent})')
        owned=identity['id'];receipt['owned_project_id']=owned
        if owned=='bef20b29eb544d18' or identity['title']!=saved['title']:raise RuntimeError('Not the owned synthetic fixture.')
        receipt['imported_project']=get(owned)
        browser('snapshot','-i');browser('click','[data-word-id="1"]');browser('click','#cut-selection')
        wait('!document.getElementById("save-status").classList.contains("saving") && document.querySelectorAll(".word.cut").length===1')
        cut=get(owned);receipt['cut_project']=cut
        if len(cut['cuts'])!=1:raise RuntimeError('Owned marker cut did not save.')
        browser('snapshot','-i');browser('click','#cut-list .cut-card-actions button:first-child')
        wait('document.getElementById("job-panel").hidden && !document.getElementById("join-preview").hidden && document.getElementById("join-player").readyState>=1',seconds=45)
        receipt['join_source_url']=ev('document.getElementById("join-player").currentSrc')
        instrument=r'''(()=>{
          const main=document.getElementById('player'),join=document.getElementById('join-player');
          const x=window.__nativeMediaKeys={start:performance.now(),events:[],keys:[],frames:[],listeners:[],stopped:false};
          const snap=()=>({ms:performance.now()-x.start,mainTime:main.currentTime,mainPaused:main.paused,joinTime:join.currentTime,joinPaused:join.paused,focus:document.activeElement.id||document.activeElement.tagName});
          for(const [id,node]of[['main',main],['join',join]])for(const type of['play','playing','pause','timeupdate','seeking','seeked','error']){
            const listener=e=>x.events.push({player:id,type,trusted:e.isTrusted,...snap()});node.addEventListener(type,listener);x.listeners.push([node,type,listener]);}
          x.key=e=>x.keys.push({key:e.key,trusted:e.isTrusted,target:e.target.id||e.target.tagName,...snap()});document.addEventListener('keydown',x.key,true);
          const each=(now,m)=>{if(x.stopped)return;x.frames.push({ms:now-x.start,mediaTime:m.mediaTime,presentedFrames:m.presentedFrames,...snap()});x.frame=join.requestVideoFrameCallback(each);};if(join.requestVideoFrameCallback)x.frame=join.requestVideoFrameCallback(each);
          x.finish=()=>{x.stopped=true;if(x.frame)join.cancelVideoFrameCallback?.(x.frame);for(const[n,t,l]of x.listeners)n.removeEventListener(t,l);document.removeEventListener('keydown',x.key,true);return{events:x.events,keys:x.keys,frames:x.frames,final:snap()};};return snap();
        })()'''
        receipt['initial']=ev(instrument);instrumented=True;browser('focus','#join-player');receipt['focused']=state()
        if receipt['focused']['focus']['id']!='join-player':raise RuntimeError('Native join control did not receive focus.')
        browser('screenshot',out/'focused-join.png');browser('record','start',out/'native-join-keyboard.mp4','--fps','30');recording=True
        browser('press','Space');time.sleep(.35);receipt['join_playing']=state()
        browser('screenshot',out/'join-playing-main-paused.png')
        browser('press','Space');time.sleep(.08);receipt['join_paused']=state()
        browser('press','Delete');browser('press','c');receipt['after_native_delete_c']=state()
        after_keys=get(owned);receipt['after_native_key_project']=after_keys
        receipt['checks']['join_space_starts_join_and_keeps_main_paused']=not receipt['join_playing']['join']['paused'] and receipt['join_playing']['join']['source']>.1 and receipt['join_playing']['main']['paused']
        receipt['checks']['join_second_space_pauses_join']=receipt['join_paused']['join']['paused'] and receipt['join_paused']['main']['paused']
        receipt['checks']['native_delete_c_do_not_edit_or_open_correction']=after_keys['revision']==cut['revision'] and after_keys['cuts']==cut['cuts'] and not receipt['after_native_delete_c']['dialogOpen']
        browser('click','#project-meta');receipt['body_focus']=state()
        if receipt['body_focus']['focus']['tag'] not in ('BODY','MAIN') or receipt['body_focus']['dialogOpen']:raise RuntimeError('Native noninteractive click did not restore page focus.')
        browser('press','Space');time.sleep(.25);receipt['body_playing']=state()
        browser('press','Space');time.sleep(.05);receipt['body_paused']=state()
        receipt['checks']['page_space_still_plays_main']=not receipt['body_playing']['main']['paused'] and receipt['body_playing']['join']['paused']
        receipt['checks']['page_second_space_pauses_main']=receipt['body_paused']['main']['paused'] and receipt['body_paused']['join']['paused']
        browser('screenshot',out/'after-body-space.png');browser('record','stop');recording=False
        observations=ev('window.__nativeMediaKeys.finish()');instrumented=False;receipt['observations']=observations
        (out/'frame-events.json').write_text(json.dumps(observations,indent=2)+'\n')
        receipt['checks']['trusted_native_join_play_events']=any(e['player']=='join' and e['type']=='playing' and e['trusted'] for e in observations['events'])
        receipt['checks']['join_video_frame_callbacks_advance']=len(observations['frames'])>=2 and observations['frames'][-1]['mediaTime']>observations['frames'][0]['mediaTime']
        receipt['browser_errors']=browser('errors');receipt['checks']['no_javascript_errors']=not receipt['browser_errors'].get('errors')
        receipt['checks']['protected_interview_unchanged']=sha(protected)==receipt['protected_project_sha256_before']
        receipt['checks']['served_code_unchanged']=hashlib.sha256(urlopen(origin+'/static/app.js',timeout=10).read()).hexdigest()==receipt['served_app_sha256']
        receipt['passed']=all(receipt['checks'].values())
    except Exception as error:
        receipt['passed']=False;receipt['error']=str(error);print(str(error),file=sys.stderr)
    finally:
        if launched:
            if instrumented:
                try:
                    observations=ev('window.__nativeMediaKeys.finish()');receipt['observations']=observations
                    (out/'frame-events.json').write_text(json.dumps(observations,indent=2)+'\n')
                except Exception as error:receipt['instrument_cleanup_error']=str(error)
            if recording:
                try:browser('record','stop')
                except Exception as error:receipt['record_cleanup_error']=str(error)
            try:browser('close');receipt['browser_closed']=True
            except Exception as error:receipt['close_error']=str(error)
            for _ in range(25):
                if not helper.owned_processes(profile):break
                time.sleep(.2)
            receipt['remaining_owned_browser_processes']=helper.owned_processes(profile)
            if not receipt['remaining_owned_browser_processes'] and profile.exists():shutil.rmtree(profile);receipt['disposable_profile_removed']=True
        receipt['finished_at']=utc();(out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
        print(json.dumps({'passed':receipt.get('passed'),'error':receipt.get('error'),'receipt':str(out/'receipt.json')}))
    return 0 if receipt.get('passed') else 1

if __name__=='__main__':raise SystemExit(main())
