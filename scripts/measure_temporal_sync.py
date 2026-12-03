#!/usr/bin/env python3
"""Supplement one static r36 picture with a fixed short-sequence clock oracle.

No app renderer, server, browser, saved project or original receipt is mutated.
The exact old pixel/uniqueness/search/timing thresholds are retained. Controls
use direct FFmpeg source-frame trims, independent of application render code.
"""
import argparse
from datetime import datetime,timezone
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT=Path(__file__).resolve().parents[1]
SOURCE_SHA='e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f'
EXPORT_SHA='22a41d7350635709cf93c050db49e588058830e952a316aae5d5735769fe098b'
PIXELS=96*54
THRESHOLDS={'maximum_normalized_mae':.06,'minimum_absolute_runner_up_gap':.0003,
            'minimum_relative_runner_up_gap':.15,'candidate_search_frames':3,
            'minimum_candidate_separation_frames':1,'video_tolerance_frames':1,
            'relative_sync_tolerance_seconds':.04}


def utc():return datetime.now(timezone.utc).isoformat()


def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda:stream.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()


def run(command,timeout=60):
    result=subprocess.run(list(map(str,command)),stdin=subprocess.DEVNULL,capture_output=True,timeout=timeout)
    if result.returncode:raise RuntimeError(result.stderr.decode(errors='replace')[-2000:])
    return result.stdout


def ffmpeg(*arguments):
    command=['ffmpeg','-nostdin','-hide_banner','-v','error','-y','-threads','2','-filter_threads','2',*map(str,arguments)]
    run(command)
    return command


def gray_sequence(path,first_frame,count,fps):
    if first_frame<0:raise ValueError('Window extends before frame zero')
    command=['ffmpeg','-nostdin','-v','error','-threads','2','-filter_threads','2',
             '-ss',f'{float(Fraction(first_frame,1)/fps):.9f}','-i',str(path),'-map','0:v:0','-an',
             '-vf','scale=96:54:flags=area,format=gray','-frames:v',str(count),'-fps_mode','passthrough',
             '-pix_fmt','gray','-f','rawvideo','pipe:1']
    data=run(command)
    return data,command


def compare(source,target,source_center_frame,target_center_frame,fps,half_width):
    radius=THRESHOLDS['candidate_search_frames'];count=half_width*2+1
    source_first=source_center_frame-half_width-radius
    target_first=target_center_frame-half_width
    reference,target_command=gray_sequence(target,target_first,count,fps)
    search,source_command=gray_sequence(source,source_first,count+radius*2,fps)
    result={'half_window_frames':half_width,'sequence_frames':count,'fps':str(fps),
            'expected_source_center_frame':source_center_frame,'target_center_frame':target_center_frame,
            'expected_source_interval_seconds':[float(Fraction(source_center_frame-half_width,1)/fps),
                                                float(Fraction(source_center_frame+half_width+1,1)/fps)],
            'target_interval_seconds':[float(Fraction(target_first,1)/fps),float(Fraction(target_first+count,1)/fps)],
            'commands':[source_command,target_command],
            'decoded_source_window_sha256':hashlib.sha256(search).hexdigest(),
            'decoded_target_window_sha256':hashlib.sha256(reference).hexdigest(),
            'thresholds':THRESHOLDS,'candidate_scores':[]}
    if len(reference)!=count*PIXELS or len(search)!=(count+radius*2)*PIXELS:
        return {**result,'status':'inconclusive','reason':'Actual decoded sequence is incomplete',
                'target_bytes':len(reference),'source_bytes':len(search)}
    for offset in range(-radius,radius+1):
        block=search[(offset+radius)*PIXELS:(offset+radius+count)*PIXELS]
        errors=[]
        for index in range(count):
            start=index*PIXELS;stop=start+PIXELS
            errors.append(sum(abs(a-b) for a,b in zip(reference[start:stop],block[start:stop]))/(PIXELS*255))
        result['candidate_scores'].append({'offset_frames':offset,'normalized_sequence_mae':sum(errors)/count,
                                            'per_frame_normalized_mae':errors})
    ranked=sorted(result['candidate_scores'],key=lambda score:score['normalized_sequence_mae'])
    best=ranked[0]
    # Distinct integer source offsets are separated by at least one complete
    # source frame. Do not exclude a close adjacent competitor to force a match.
    runner=next(score for score in ranked[1:] if abs(score['offset_frames']-best['offset_frames'])>=THRESHOLDS['minimum_candidate_separation_frames'])
    gap=runner['normalized_sequence_mae']-best['normalized_sequence_mae']
    required=max(THRESHOLDS['minimum_absolute_runner_up_gap'],best['normalized_sequence_mae']*THRESHOLDS['minimum_relative_runner_up_gap'])
    reason=None
    if best['normalized_sequence_mae']>THRESHOLDS['maximum_normalized_mae']:
        reason='Best sequence differs too much from the source'
    elif gap<required:
        reason='A distinct source-frame offset is too similar to identify the sequence uniquely'
    elif abs(best['offset_frames'])==radius:
        reason='Best sequence reaches the unchanged search boundary'
    result.update(status='inconclusive' if reason else 'pass' if abs(best['offset_frames'])<=THRESHOLDS['video_tolerance_frames'] else 'fail',
                  best_offset_frames=best['offset_frames'],best_offset_seconds=float(Fraction(best['offset_frames'],1)/fps),
                  best_normalized_mae=best['normalized_sequence_mae'],runner_up_offset_frames=runner['offset_frames'],
                  runner_up_normalized_mae=runner['normalized_sequence_mae'],runner_up_gap=gap,required_runner_up_gap=required)
    if reason:result['reason']=reason
    return result


def controls(directory):
    directory.mkdir()
    source=directory/'coded-source.mp4'
    command=ffmpeg('-f','lavfi','-i',"nullsrc=s=160x80:r=25:d=3.6,geq=lum='if(bitand(N,pow(2,floor(X/16))),235,16)':cb=128:cr=128",
                   '-frames:v',90,'-c:v','libx264','-preset','ultrafast','-crf',0,'-pix_fmt','yuv420p','-threads',2,source)
    result={'provenance':'Generated frame-index bars, CC0-1.0. No renderer, recognizer or external/customer media.',
            'source_sha256':sha(source),'generation_command':command,'offset_cases':[]}
    for offset in (-1,0,1):
        target=directory/f'target-offset-{offset:+d}.mp4'
        first=45-12+offset
        trim=ffmpeg('-i',source,'-vf',f'trim=start_frame={first}:end_frame={first+25},setpts=PTS-STARTPTS',
                    '-an','-c:v','libx264','-preset','veryfast','-crf',20,'-pix_fmt','yuv420p','-threads',2,target)
        case={'injected_source_offset_frames':offset,'target_sha256':sha(target),'direct_trim_command':trim,
              'measurements':[compare(source,target,45,12,Fraction(25),half) for half in (6,12)]}
        case['passed']=all(m['status']=='pass' and m['best_offset_frames']==offset for m in case['measurements'])
        result['offset_cases'].append(case)
    # A constant sequence must remain ambiguous; movement is evidence, never
    # assumed. This is an independent negative control, not a product test.
    static=directory/'static-source.mp4'
    static_command=ffmpeg('-f','lavfi','-i','color=gray:size=160x80:rate=25:duration=3.6',
                          '-c:v','libx264','-preset','ultrafast','-crf',0,'-pix_fmt','yuv420p','-threads',2,static)
    static_target=directory/'static-target.mp4'
    static_trim=ffmpeg('-i',static,'-vf','trim=start_frame=33:end_frame=58,setpts=PTS-STARTPTS','-an',
                       '-c:v','libx264','-preset','veryfast','-crf',20,'-pix_fmt','yuv420p','-threads',2,static_target)
    negative=[compare(static,static_target,45,12,Fraction(25),half) for half in (6,12)]
    result['static_negative_control']={'commands':[static_command,static_trim],'source_sha256':sha(static),
                                        'target_sha256':sha(static_target),'measurements':negative,
                                        'passed':all(m['status']=='inconclusive' for m in negative)}
    result['passed']=all(case['passed'] for case in result['offset_cases']) and result['static_negative_control']['passed']
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    output=args.output.resolve()
    if output.exists():raise RuntimeError('Use a new evidence directory; previous receipts must remain unchanged.')
    output.mkdir(parents=True)
    source=ROOT/'benchmark/fixture-30m.mp4'
    exported=ROOT/'data/projects/bef20b29eb544d18/exports/cut-r36.mp4'
    original=ROOT/'evidence/interview-sync-r36.json'
    started=time.monotonic()
    result={'created_at':utc(),'script_sha256':sha(Path(__file__)),'status':'error',
            'purpose':'Supplement the exact original r36 source8.16/edit3.32 video and relative-sync component only.',
            'limitations':['No hearing, lip-sync, editorial acceptance, speech recognition or Descript comparison.',
                           'Fixed13/25-frame windows and unchanged thresholds; sampled temporal content only.',
                           'Original34pass/0fail/2inconclusive receipt is preserved, never relabeled.']}
    try:
        initial={str(path):sha(path) for path in (source,exported,original)}
        result['input_sha256']=initial
        if initial[str(source)]!=SOURCE_SHA or initial[str(exported)]!=EXPORT_SHA:
            raise ValueError('Frozen source or r36 MP4 hash differs from the pinned original input')
        previous=json.loads(original.read_text())
        if previous['source']['sha256']!=SOURCE_SHA or previous['export']['sha256']!=EXPORT_SHA:
            raise ValueError('The original receipt references different media')
        sample=next(s for s in previous['samples'] if s['range_index']==0 and s['position']=='middle')
        if sample['source_time']!=8.16 or sample['edit_time']!=3.32 or sample['video']['status']!='inconclusive':
            raise ValueError('This utility only supplements the pinned static-picture component')
        result['original_component']=sample
        result['controls']=controls(output/'controls')
        actual=[compare(source,exported,204,83,Fraction(25),half) for half in (6,12)]
        result['actual_measurements']=actual
        identifiable=[m for m in actual if m['status']!='inconclusive']
        offsets={m['best_offset_frames'] for m in identifiable}
        if not result['controls']['passed']:
            result['status']='error';result['reason']='Synthetic sequence controls failed'
        elif any(m['status']=='fail' for m in actual) or len(offsets)>1:
            result['status']='fail';result['reason']='Identifiable sequence offsets fail or disagree'
        elif not identifiable:
            result['status']='inconclusive';result['reason']='Both fixed temporal windows remain ambiguous'
        else:
            offset=next(iter(offsets));relative=sample['audio']['offset_seconds']-offset/25
            result['supplemental_video']={'status':'pass','offset_frames':offset,'offset_seconds':offset/25,
                                          'identifiable_window_half_widths':[m['half_window_frames'] for m in identifiable]}
            result['supplemental_relative_sync']={'status':'pass' if sample['audio']['status']=='pass' and abs(relative)<=THRESHOLDS['relative_sync_tolerance_seconds'] else 'fail',
                                                  'audio_minus_video_offset_seconds':relative,
                                                  'uses_unchanged_original_audio_component':True}
            result['status']=result['supplemental_relative_sync']['status']
        result['inputs_unchanged']=all(sha(path)==initial[str(path)] for path in (source,exported,original))
        if not result['inputs_unchanged']:result['status']='error';result['reason']='An input changed during measurement'
    except Exception as error:
        result['status']='error';result['reason']=str(error)
    result['finished_at']=utc();result['elapsed_seconds']=time.monotonic()-started
    (output/'receipt.json').write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'status':result['status'],'reason':result.get('reason'),
                      'controls_passed':result.get('controls',{}).get('passed'),
                      'actual':[{'half':m['half_window_frames'],'status':m['status'],'offset':m.get('best_offset_frames'),
                                 'gap':m.get('runner_up_gap'),'required':m.get('required_runner_up_gap')} for m in result.get('actual_measurements',[])],
                      'receipt':str(output/'receipt.json')}))
    return {'pass':0,'fail':1,'inconclusive':2,'error':3}[result['status']]

if __name__=='__main__':raise SystemExit(main())
