#!/usr/bin/env python3
"""Actual native import/play of one generated retained frame; no recognition."""
import argparse
from datetime import datetime,timezone
from fractions import Fraction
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
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    out=args.output.resolve()
    if out.exists():raise RuntimeError('Use a new evidence directory; prior observations must be preserved.')
    out.mkdir(parents=True)
    origin='http://127.0.0.1:8765'
    profile=out/'browser-profile';config=out/'browser-config.json'
    config.write_text('{"plugins":[],"headed":false}\n')
    session='mte-one-frame-'+hashlib.sha256(str(out).encode()).hexdigest()[:10]
    binary=shutil.which('agent-browser');chromium=shutil.which('chromium') or shutil.which('chromium-browser')
    if not binary or not chromium:raise RuntimeError('Existing agent-browser/Chromium required; no installation is performed.')
    helper_spec=importlib.util.spec_from_file_location('edit_playback_helper',ROOT/'scripts/verify_edit_playback.py')
    helper=importlib.util.module_from_spec(helper_spec);helper_spec.loader.exec_module(helper)
    protected=ROOT/'data/projects/bef20b29eb544d18/project.json'
    receipt={'started_at':utc(),'script_sha256':sha(Path(__file__)),'session':session,'commands':[],
             'synthetic':True,'recognition_run':False,'speaker_labels':'Unassigned only',
             'protected_project_sha256_before':sha(protected),'checks':{},'limits':[
                 'Only this generated native portable test project is imported. No original interview edit or app/server mutation.',
                 'Frame callbacks, native events and drawn source pixels are observations, not speech/lip-sync/editorial review.',
                 'A play event may occur after the playback clock advances within this16.683ms frame. Its decoded pixel code and in-range timestamp are checked; no2ms event-dispatch deadline is assumed.']}
    launched=False
    env={**os.environ,'AGENT_BROWSER_PLUGINS':'[]','AGENT_BROWSER_RESTORE_SAVE':'never'}

    def browser(*arguments):
        command=[binary,'--session',session,'--namespace',session,'--json','--config',str(config),
                 '--profile',str(profile),'--executable-path',chromium,*map(str,arguments)]
        result=subprocess.run(command,capture_output=True,text=True,timeout=45,env=env)
        receipt['commands'].append({'at':utc(),'arguments':list(map(str,arguments)),'returncode':result.returncode})
        if result.returncode:raise RuntimeError((result.stderr or result.stdout)[-3000:])
        value=json.loads(result.stdout)
        if not value.get('success'):raise RuntimeError(str(value.get('error')))
        return value.get('data',{})

    def ev(code):return browser('eval',code).get('result')

    def wait(code,seconds=20):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            if ev(code):return
            time.sleep(.1)
        raise RuntimeError('Native condition timed out: '+code)

    def get_project(project_id):
        with urlopen(origin+'/api/projects/'+project_id,timeout=10) as response:return json.load(response)

    try:
        source=out/'synthetic-5994.mp4'
        pattern="nullsrc=s=320x180:r=60000/1001:d=3.003,geq=lum='if(bitand(N,pow(2,floor(X/32))),235,16)':cb=128:cr=128"
        command=['ffmpeg','-nostdin','-v','error','-y','-threads','2','-filter_threads','2',
                 '-f','lavfi','-i',pattern,'-f','lavfi','-i','sine=frequency=1000:sample_rate=48000:duration=3.003',
                 '-frames:v','180','-c:v','libx264','-preset','ultrafast','-crf','0','-pix_fmt','yuv420p',
                 '-video_track_timescale','60000','-c:a','aac','-b:a','128k','-threads','2',str(source)]
        subprocess.run(command,stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=45)
        receipt['generation_command']=command
        metadata=media.probe_media(source);metadata['file']='media/source.mp4'
        saved=domain.new_project('synthetic5994','Synthetic one-frame 59.94 fps regression',metadata)
        first=18*1001/60000;end=19*1001/60000
        saved=domain.set_transcript(saved,[{'text':'TEST_SOURCE_BEGIN','start':.1,'end':.2},
                                          {'text':'TEST_FRAME_18','start':first,'end':end},
                                          {'text':'TEST_SOURCE_END','start':2,'end':2.2}],
                                    {'model':'synthetic frame markers, no recognition','speaker_method':'unassigned synthetic markers'})
        for ids in ([0],[2]):saved=domain.apply_edit(saved,{'action':'cut','word_ids':ids,'revision':saved['revision']})
        # Remove unused default speaker slots in this explicitly synthetic fixture.
        saved['edits']['speakers']={'s1':'Unassigned'}
        domain.validate_project(saved)
        prefix,suffix=saved['edits']['cuts']
        for cut,start,stop in ((prefix,0,first),(suffix,end,metadata['duration'])):
            saved=domain.apply_edit(saved,{'action':'cut_boundary','cut_id':cut['id'],'start':start,'end':stop,'revision':saved['revision']})
        ranges=domain.keep_ranges(saved)
        if len(ranges)!=1 or round((ranges[0]['source_end']-ranges[0]['source_start'])*60000/1001)!=1:
            raise RuntimeError('Synthetic project did not contain exactly one retained source frame.')
        original=out/'synthetic-project.json';content=json.dumps(saved,ensure_ascii=False).encode();original.write_bytes(content)
        portable=out/'synthetic-one-frame.mhte'
        with zipfile.ZipFile(portable,'w',compression=zipfile.ZIP_STORED) as archive:
            archive.writestr('project.json',content);archive.write(source,'media/source.mp4')
            archive.writestr('checksums.json',json.dumps({'project.json':hashlib.sha256(content).hexdigest(),'media/source.mp4':metadata['sha256']}))
            archive.writestr('ATTRIBUTION.txt','Generated coded-frame video and sine audio; CC0-1.0. Synthetic unassigned frame markers, not recognized speech. No interview/customer media.\n')
        receipt.update(source_sha256=sha(source),portable_sha256=sha(portable),native_input_project_sha256=sha(original),
                       retained_source_frame=18,expected_source_interval=[first,end],native_input_ranges=ranges)
        with urlopen(origin+'/static/app.js',timeout=10) as response:receipt['served_app_sha256']=hashlib.sha256(response.read()).hexdigest()
        browser('open',origin);launched=True;browser('set','viewport','1440','1000')
        wait('!document.getElementById("import-media").disabled')
        receipt['initial_snapshot']=browser('snapshot','-i')
        receipt['owned_browser_processes']=helper.owned_processes(profile)
        if not receipt['owned_browser_processes']:raise RuntimeError('Owned browser profile could not be established.')
        # Real hidden file-input upload invokes the application's normal portable-open handler.
        browser('upload','#project-input',portable)
        wait('!document.getElementById("editor").hidden && document.getElementById("player").readyState>=2 && !document.getElementById("player").seeking')
        identity=ev('({id:new URL(location.href).searchParams.get("project"),title:document.getElementById("project-title").textContent})')
        project_id=identity['id']
        if not project_id or project_id=='bef20b29eb544d18' or identity['title']!=saved['title']:
            raise RuntimeError('Native import did not select the explicitly synthetic project.')
        actual=get_project(project_id)
        receipt['owned_project_id']=project_id
        receipt['imported_project']=actual
        receipt['checks']['normal_portable_file_input_import']=actual['media']['sha256']==metadata['sha256'] and len(actual['ranges'])==1 and len(actual['words'])==3
        receipt['checks']['unassigned_synthetic_markers_only']=actual['speakers']=={'s1':'Unassigned'} and all(w['speaker']=='s1' for w in actual['words'])
        receipt['checks']['one_retained_frame_actual_domain']=round(actual['duration']*60000/1001)==1
        receipt['native_snapshot']=browser('snapshot','-i')
        instrument=r'''(()=>{
          const p=document.getElementById('player');const canvas=document.createElement('canvas');canvas.width=10;canvas.height=1;
          const ctx=canvas.getContext('2d',{willReadFrequently:true});
          const x=window.__singleFrameNative={start:performance.now(),events:[],frames:[],stopped:false,errors:[],listeners:[]};
          function snap(){let code=null;try{ctx.drawImage(p,0,0,10,1);const rgba=ctx.getImageData(0,0,10,1).data;code=0;for(let i=0;i<10;i++)if(rgba[i*4]>128)code|=1<<i;}catch(e){x.errors.push(String(e));}
            return {ms:performance.now()-x.start,source:p.currentTime,paused:p.paused,seeking:p.seeking,ready:p.readyState,code,rate:p.playbackRate};}
          x.snap=snap;
          for(const name of ['play','playing','pause','seeking','seeked','loadeddata','timeupdate','ended','error']){
            const listener=e=>x.events.push({type:name,trusted:e.isTrusted,...snap()});p.addEventListener(name,listener);x.listeners.push([name,listener]);}
          const each=(now,m)=>{if(x.stopped)return;x.frames.push({ms:now-x.start,mediaTime:m.mediaTime,presentedFrames:m.presentedFrames,...snap()});x.frameId=p.requestVideoFrameCallback(each);};
          if(p.requestVideoFrameCallback)x.frameId=p.requestVideoFrameCallback(each);
          x.finish=()=>{x.stopped=true;if(x.frameId)p.cancelVideoFrameCallback?.(x.frameId);for(const[n,l]of x.listeners)p.removeEventListener(n,l);return {events:x.events,frames:x.frames,errors:x.errors,final:snap()};};
          return snap();
        })()'''
        receipt['initial_decoded_frame']=ev(instrument)
        browser('screenshot',out/'before-play.png')
        # Clicking the actual retained marker and Play are the only playback actions.
        browser('click','[data-word-id="1"]')
        wait('!document.getElementById("player").seeking')
        receipt['before_play']=ev('window.__singleFrameNative.snap()')
        browser('record','start',out/'native-one-frame-play.mp4','--fps','30')
        browser('click','#play-pause')
        time.sleep(.5)
        browser('screenshot',out/'after-play.png')
        browser('record','stop')
        observations=ev('window.__singleFrameNative.finish()')
        (out/'frame-events.json').write_text(json.dumps(observations,indent=2)+'\n')
        receipt['observations']=observations
        native_starts=[e for e in observations['events'] if e['type'] in ('play','playing') and e['trusted'] and not e['paused']]
        receipt['checks']['initial_decoded_picture_is_source_frame18']=receipt['before_play']['code']==18 and abs(receipt['before_play']['source']-first)<.0001
        receipt['checks']['trusted_native_play_begins_with_frame18']=any(e['code']==18 and first<=e['source']<end for e in native_starts)
        receipt['checks']['native_player_pauses_after_short_retained_ending']=observations['final']['paused'] and observations['final']['source']>=first
        receipt['checks']['one_times_playback']=all(e['rate']==1 for e in observations['events'])
        receipt['checks']['no_frame_read_errors']=not observations['errors']
        receipt['browser_errors']=browser('errors')
        receipt['checks']['no_javascript_errors']=not receipt['browser_errors'].get('errors')
        receipt['served_code_unchanged']=receipt['served_app_sha256']==hashlib.sha256(urlopen(origin+'/static/app.js',timeout=10).read()).hexdigest()
        receipt['checks']['protected_interview_project_unchanged']=sha(protected)==receipt['protected_project_sha256_before']
        receipt['passed']=all(receipt['checks'].values()) and receipt['served_code_unchanged']
    except Exception as error:
        receipt['passed']=False;receipt['error']=str(error)
        print('Native fractional regression:',str(error),file=sys.stderr)
    finally:
        if launched:
            try:browser('close');receipt['browser_closed']=True
            except Exception as error:receipt['close_error']=str(error)
            for _ in range(25):
                if not helper.owned_processes(profile):break
                time.sleep(.2)
            receipt['remaining_owned_browser_processes']=helper.owned_processes(profile)
            if not receipt['remaining_owned_browser_processes'] and profile.exists():
                shutil.rmtree(profile);receipt['disposable_profile_removed']=True
        receipt['finished_at']=utc()
        (out/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
        print(json.dumps({'passed':receipt.get('passed'),'receipt':str(out/'receipt.json'),'error':receipt.get('error')}))
    return 0 if receipt.get('passed') else 1

if __name__=='__main__':raise SystemExit(main())
