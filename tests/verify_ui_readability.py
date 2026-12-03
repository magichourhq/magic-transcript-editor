#!/usr/bin/env python3
"""Read-only, actual-browser transcript/caption contrast and layout receipt.

Uses an existing local agent-browser/Chromium, never imports or edits projects.
The scanner measures computed solid-color text contrast, not a WCAG certification.
"""
import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SCAN = r"""(() => {
 const rgba = value => (value.match(/[\d.]+/g)||[]).map(Number);
 const blend = (top,bottom) => [0,1,2].map(i=>top[i]*(top[3]??1)+bottom[i]*(1-(top[3]??1))).concat(1);
 const background = el => {
   const layers=[];
   for(let node=el;node;node=node.parentElement) layers.push(rgba(getComputedStyle(node).backgroundColor));
   return layers.reverse().reduce((below,above)=>above.length?blend(above,below):below,[255,255,255,1]);
 };
 const luminance = rgb => rgb.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
 const rows=[], styles=new Set();
 for(const el of document.querySelectorAll('body *')) {
   if(!el.getClientRects().length || el.closest('[hidden],.sr-only,[aria-hidden="true"],button:disabled,select:disabled')) continue;
   const text=Array.from(el.childNodes).filter(n=>n.nodeType===Node.TEXT_NODE).map(n=>n.textContent).join('').trim() || (el.matches('input:not([type=range]),textarea')?el.value:'');
   if(!text || el.matches('script,style,option,video')) continue;
   const css=getComputedStyle(el); if(css.visibility!=='visible') continue;
   const bg=background(el),fg=blend(rgba(css.color),bg);
   const a=luminance(fg),b=luminance(bg),contrast=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
   const key=[el.tagName,el.className,css.fontSize,css.color,bg.join(',')].join('|');
   if(styles.has(key)) continue; styles.add(key);
   rows.push({selector:el.id?'#'+el.id:el.tagName.toLowerCase()+'.'+String(el.className).replaceAll(' ','.'),text:text.slice(0,90),font_px:parseFloat(css.fontSize),foreground:css.color,background:bg.slice(0,3).map(Math.round),contrast:+contrast.toFixed(3)});
 }
 const targets=Array.from(document.querySelectorAll('button:not(.word),select,input:not([type=hidden]),a.export-file')).filter(el=>el.getClientRects().length&&!el.closest('[hidden]')).map(el=>{const r=el.getBoundingClientRect();return {selector:el.id?'#'+el.id:el.tagName.toLowerCase()+'.'+String(el.className).replaceAll(' ','.'),text:(el.textContent||el.getAttribute('aria-label')||'').trim().slice(0,60),width:+r.width.toFixed(2),height:+r.height.toFixed(2)};});
 const visibleRows=rows.filter(row=>!row.selector.includes('empty-anchor'));
 const minimumTarget=innerWidth<=650?44:32;
 return {viewport:{width:innerWidth,height:innerHeight,scroll_width:document.documentElement.scrollWidth},words:document.querySelectorAll('.word').length,caption_rows:document.querySelectorAll('.caption-row').length,text_styles:rows,contrast_failures:visibleRows.filter(row=>row.contrast<4.5),small_text:visibleRows.filter(row=>row.font_px<12),minimum_target_px:minimumTarget,targets,small_targets:targets.filter(row=>row.width<minimumTarget||row.height<minimumTarget)};
})()"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage', required=True)
    parser.add_argument('--project', default='bef20b29eb544d18')
    parser.add_argument('--url', default='http://127.0.0.1:8765')
    parser.add_argument('--session', default='magic-transcript-editor-readability')
    parser.add_argument('--require-pass', action='store_true')
    args = parser.parse_args()
    output = ROOT / 'evidence/ui-readability'
    output.mkdir(parents=True, exist_ok=True)
    browser = shutil.which('agent-browser')
    chromium = shutil.which('chromium')
    if not browser or not chromium:
        parser.error('Existing agent-browser and Chromium required. No installation is performed.')
    receipt = {'started_at_utc': datetime.now(timezone.utc).isoformat(), 'url': args.url, 'project': args.project,
               'stage': args.stage, 'session': args.session, 'project_mutations': False,
               'styles_sha256': hashlib.sha256((ROOT/'magic_transcript_editor/static/styles.css').read_bytes()).hexdigest(), 'states': {}}

    def command(*cmd, launch=False):
        invocation = [browser, '--session', args.session, '--json']
        if launch:
            invocation += ['--profile', str(ROOT/'tests/browser-smoke/readability-profile'), '--executable-path', chromium]
        result = subprocess.run(invocation+list(cmd), text=True, capture_output=True, timeout=45)
        if result.returncode:
            raise RuntimeError((result.stderr or result.stdout)[-2000:])
        payload = json.loads(result.stdout)
        if not payload.get('success'):
            raise RuntimeError(str(payload.get('error')))
        return payload.get('data', {})

    def evaluate(js):
        return command('eval', js).get('result')

    def capture(name, target=None):
        evaluate("window.scrollTo(0,0)")
        if target:
            evaluate(f"document.querySelector({json.dumps(target)}).scrollIntoView({{block:'start'}})")
        receipt['states'][name] = evaluate(SCAN)
        command('screenshot', str(output/f'{args.stage}-{name}.png'))

    try:
        project_path = ROOT/'data/projects'/args.project/'project.json'
        before = hashlib.sha256(project_path.read_bytes()).hexdigest() if project_path.exists() else None
        command('open', args.url+'/?project='+args.project, launch=True)
        command('wait', '--fn', "document.querySelectorAll('.word').length>4000")
        command('wait', '--fn', "document.getElementById('player').readyState>=2")
        for width,height,label in ((1440,1000,'desktop'),(1000,1000,'tablet'),(390,844,'mobile')):
            command('set','viewport',str(width),str(height))
            command('click','#transcript-tab')
            capture(label)
            if label == 'mobile':
                capture('mobile-transcript','.document-panel')
            command('click','#captions-tab')
            capture(label+'-captions','.document-panel' if label=='mobile' else None)
        command('set','viewport','1440','1000')
        command('click','#speaker-settings')
        capture('speakers')
        command('click','#dialog-cancel')
        command('open',args.url+'/')
        command('wait','--fn',"!document.getElementById('empty-state').hidden")
        for width,height,label in ((1440,1000,'empty-desktop'),(390,844,'empty-mobile')):
            command('set','viewport',str(width),str(height))
            capture(label)
        receipt['page_errors'] = command('errors')
        receipt['project_bytes_unchanged'] = before is not None and before == hashlib.sha256(project_path.read_bytes()).hexdigest()
        receipt['passed'] = receipt['project_bytes_unchanged'] and not receipt['page_errors'].get('errors') and all(
            not state['contrast_failures'] and not state['small_text'] and not state['small_targets']
            and state['viewport']['width']==state['viewport']['scroll_width'] for state in receipt['states'].values())
    finally:
        try:
            command('close')
            receipt['browser_closed'] = True
        except Exception as error:
            receipt['close_error'] = str(error)
        receipt['finished_at_utc'] = datetime.now(timezone.utc).isoformat()
        (output/f'{args.stage}-receipt.json').write_text(json.dumps(receipt,indent=2)+'\n')
    print(json.dumps({'passed':receipt.get('passed'), 'states':{name:{'contrast_failures':len(state['contrast_failures']),'small_text':len(state['small_text']),'small_targets':len(state['small_targets']),'overflow':state['viewport']['scroll_width']-state['viewport']['width']} for name,state in receipt['states'].items()}},indent=2))
    if args.require_pass and not receipt.get('passed'):
        raise SystemExit(1)


if __name__=='__main__':
    main()
