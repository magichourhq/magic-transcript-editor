#!/usr/bin/env python3
"""Reproduce dense joins with current renderer; runtime mux option experiment only."""
import argparse
from fractions import Fraction
import importlib.util
import hashlib
import subprocess
import types
import json
from pathlib import Path
import shutil
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
# Load the reviewed baseline in this process only. Reproduction must not
# temporarily replace the shared application's working-tree module.
BASELINE_COMMIT = "7cdad49"
baseline_code = subprocess.check_output(["git", "show", f"{BASELINE_COMMIT}:magic_transcript_editor/media.py"], cwd=ROOT)
media = types.ModuleType("magic_transcript_editor._clock_review_baseline")
media.__package__ = "magic_transcript_editor"
media.__file__ = str(ROOT / "magic_transcript_editor/media.py")
exec(compile(baseline_code, media.__file__, "exec"), media.__dict__)
spec=importlib.util.spec_from_file_location('geometry_review',ROOT/'scripts/verify_media_geometry_review.py')
review=importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)
parser=argparse.ArgumentParser()
parser.add_argument('--mode',choices=('baseline','mov','mov-duration'),required=True)
parser.add_argument('--rate',type=int,default=60000)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
args.output.mkdir(parents=True,exist_ok=True)
source=ROOT/f'evidence/media-geometry-review/fractional-dense-before/{args.rate}-1001.mov'
project=review.project_for(source)
old=json.loads((source.parent/'receipt.json').read_text())
case=next(c for c in old['cases'] if c['case']==f'{args.rate}-1001')
commands=[]
original=media.run_command

def run(command,*positional,**keyword):
    command=list(command)
    if command[0].endswith('ffmpeg'):
        if str(command[-1]).endswith('.mkv') and args.mode!='baseline':
            command[-1:-1]=['-f','mov','-video_track_timescale',str(args.rate)]
        if '-f' in command and command[command.index('-f')+1]=='concat':
            listing=Path(command[command.index('-i')+1])
            for name in ('part-00000.mkv','part-00059.mkv'):
                shutil.copy2(listing.parent/name,args.output/name)
            shutil.copy2(listing,args.output/'concat-original.txt')
            if args.mode=='mov-duration':
                listing.write_text(''.join(f"file 'part-{i:05d}.mkv'\nduration {float(Fraction(b-a,1)/Fraction(args.rate,1001)):.12f}\n" for i,(a,b) in enumerate(case['frame_pairs'])))
            if args.mode!='baseline':
                command[-1:-1]=['-video_track_timescale',str(args.rate)]
        commands.append(command)
    return original(command,*positional,**keyword)

media.run_command=run
output=args.output/'cut.mp4'
receipt={'mode':args.mode,'rate':args.rate,'source_sha256':media.sha256_file(source),'media_py_sha256':hashlib.sha256(baseline_code).hexdigest(),'baseline_commit':BASELINE_COMMIT,'working_tree_media_sha256':media.sha256_file(ROOT/'magic_transcript_editor/media.py')}
try:
    receipt['render']=media.render_ranges(project,source,case['ranges'],output,args.output/'work')
except Exception as error:
    receipt['error']=str(error)
finally:
    media.run_command=original
receipt['commands']=commands
receipt['clocks']={}
for path in [args.output/'part-00000.mkv',args.output/'part-00059.mkv',output]:
    if path.exists():
        raw=json.loads(review.command(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=time_base,duration,nb_frames:frame=best_effort_timestamp,pkt_duration','-show_frames','-of','json',path]))
        stream=raw['streams'][0]
        tb=Fraction(stream['time_base'])
        pts=[f['best_effort_timestamp'] for f in raw['frames'] if 'best_effort_timestamp' in f]
        errors=[Fraction(p)*tb-Fraction(i*1001,args.rate) for i,p in enumerate(pts)]
        receipt['clocks'][path.name]={'ffprobe_raw':raw,'max_abs_frame_grid_error_seconds':float(max(map(abs,errors),default=0)),'sha256':media.sha256_file(path)}
if output.exists():
    actual=review.gray(output,'10:1',10000)
    codes=[sum(1<<bit for bit,level in enumerate(actual[i:i+10]) if level>128) for i in range(0,len(actual),10)]
    expected=[frame for a,b in case['frame_pairs'] for frame in range(a,b)]
    receipt['frame_count']=len(codes)
    receipt['picture_mismatches']=[(i,a,b) for i,(a,b) in enumerate(zip(expected,codes)) if a!=b]
    receipt['audio_offsets']=review.audio_offsets(source,output,case['frame_pairs'],Fraction(args.rate,1001))
    receipt['streams']=review.probe(output)['streams']
(args.output/'receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps({'mode':args.mode,'rate':args.rate,'error':receipt.get('error'),'clocks':{k:{'time_base':v['ffprobe_raw']['streams'][0]['time_base'],'max_error':v['max_abs_frame_grid_error_seconds']} for k,v in receipt['clocks'].items()},'picture_mismatches':len(receipt.get('picture_mismatches',[])),'max_audio_offset':max((abs(x.get('offset_seconds',0)) for x in receipt.get('audio_offsets',[])),default=None)}))
