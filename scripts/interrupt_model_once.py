#!/usr/bin/env python3
"""One bounded, owned-server SIGKILL test after a real ASR chunk is durable.

Never run against an arbitrary PID: identity, project, job and active chunk must
all match this checkout. Preserves the completed chunk and project as recovery
inputs. Restart/resume is a separate deliberate step.
"""
import argparse,hashlib,json,os,signal,subprocess,time
from datetime import datetime,timezone
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
def stamp():return datetime.now(timezone.utc).isoformat()
def digest(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def proc_state(pid):
    try:return Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1].split()[0]
    except FileNotFoundError:return None

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--project',required=True);p.add_argument('--job',required=True)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--timeout',type=float,default=900)
    args=p.parse_args()
    project_dir=ROOT/'data/projects'/args.project
    project=json.loads((project_dir/'project.json').read_text())
    assert project['id']==args.project and not project['words']
    server=json.loads((ROOT/'data/server.json').read_text());pid=server['pid']
    cmd=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
    assert cmd[:3]==[b'python3',b'-m',b'magic_transcript_editor']
    assert Path(f'/proc/{pid}/cwd').resolve()==ROOT
    original_start=Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1].split()[19]
    receipt={'started_at':stamp(),'test':'actual model process parent death after first durable chunk',
             'server_pid':pid,'project_id':args.project,'job_id':args.job,'source_sha256':project['media']['sha256'],
             'module_sha256':{name:digest(ROOT/'magic_transcript_editor'/name)for name in ['media.py','child_process.py','transcription.py']},
             'initial_project_sha256':digest(project_dir/'project.json')}
    print(json.dumps({'waiting_for':'durable chunk0 and active chunk1','server_pid':pid,'project_id':args.project}),flush=True)
    try:
        started=time.monotonic();first=project_dir/'.work/transcription-v1/chunk-0000.receipt.json'
        raw=first.with_name('chunk-0000.json');target=str(project_dir/'.work/transcription-v1/chunk-0001.wav')
        child=None
        while time.monotonic()-started<args.timeout:
            job=json.loads((ROOT/'data/jobs'/f'{args.job}.json').read_text())
            assert job['project_id']==args.project and job['kind']=='transcribe'
            if job['status'] not in ('running','queued'):raise RuntimeError(f'Job became {job["status"]} before requested interruption')
            assert json.loads((ROOT/'data/server.json').read_text())['pid']==pid
            assert Path(f'/proc/{pid}/stat').read_text().split(') ',1)[1].split()[19]==original_start
            if first.exists() and raw.exists():
                chunk_receipt=json.loads(first.read_text())
                assert chunk_receipt['sha256']==digest(raw)
                children=subprocess.run(['ps','-o','pid=','--ppid',str(pid)],capture_output=True,text=True,check=False).stdout.split()
                for candidate in children:
                    try:arguments=Path(f'/proc/{candidate}/cmdline').read_bytes().decode().split('\0')
                    except FileNotFoundError:continue
                    if arguments and arguments[0]==str(ROOT/'model-pack/whisper-cli') and target in arguments:
                        child=int(candidate);break
            if child:break
            time.sleep(1)
        if not child:raise RuntimeError('No matching owned second-chunk recognizer before timeout; nothing signaled')
        receipt.update(interrupted_at=stamp(),child_pid=child,child_arguments=arguments,
                       completed_chunk_sha256=digest(raw),completed_chunk_receipt=chunk_receipt,
                       project_sha256_before_signal=digest(project_dir/'project.json'))
        os.kill(pid,signal.SIGKILL)
        observations=[]
        for _ in range(50):
            state=proc_state(child);observations.append({'at':stamp(),'state':state})
            if state in (None,'Z'):break
            time.sleep(.1)
        receipt['child_observations']=observations
        receipt['child_stopped']=observations[-1]['state'] in (None,'Z')
        receipt['project_saved_unchanged']=digest(project_dir/'project.json')==receipt['project_sha256_before_signal']
        receipt['completed_chunk_unchanged']=digest(raw)==receipt['completed_chunk_sha256']
        assert receipt['child_stopped'] and receipt['project_saved_unchanged'] and receipt['completed_chunk_unchanged']
        receipt['passed']=True
        print(json.dumps({k:receipt[k]for k in ['interrupted_at','server_pid','child_pid','child_stopped','project_saved_unchanged','completed_chunk_unchanged','passed']}),flush=True)
    except Exception as error:
        receipt.update(passed=False,error=str(error));raise
    finally:
        receipt['finished_at']=stamp();args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(receipt,indent=2)+'\n')

if __name__=='__main__':main()
