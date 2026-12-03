"""Keyboard continuity through real transcript rendering and domain edit views."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from magic_transcript_editor import domain

ROOT = Path(__file__).resolve().parents[1]
APP = Path(os.environ.get("MTE_FOCUS_TEST_APP", ROOT / "magic_transcript_editor/static/app.js"))
NODE = shutil.which("node")

HARNESS = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
let document;
class Element {
  constructor(tag='div') {this.tagName=tag;this.children=[];this.parentElement=null;this.dataset={};this.attributes={};this.listeners={};this.scrollTop=0;this.className='';
    this.classList={add:(c)=>this.toggle(c,true),remove:(c)=>this.toggle(c,false),toggle:(c,v)=>this.toggle(c,v)};}
  toggle(c,v){const s=new Set(this.className.split(/\s+/).filter(Boolean));if(v??!s.has(c))s.add(c);else s.delete(c);this.className=[...s].join(' ');}
  addEventListener(n,f){this.listeners[n]=f;} setAttribute(n,v){this.attributes[n]=String(v);} removeAttribute(n){delete this.attributes[n];}
  append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
  get firstChild(){return this.children[0]||null;}
  replaceChildren(...nodes){if(document.activeElement!==this&&this.contains(document.activeElement))document.activeElement=document.body;for(const n of this.children)n.parentElement=null;this.children=[];this.append(...nodes);}
  contains(n){for(let p=n;p;p=p.parentElement)if(p===this)return true;return false;}
  matches(selector){if(selector.startsWith('[data-word-id='))return this.dataset.wordId==selector.match(/"([0-9]+)"/)[1];if(selector==='.word')return this.className.split(/\s+/).includes('word');return false;}
  closest(s){for(let n=this;n;n=n.parentElement)if(n.matches(s))return n;return null;}
  querySelectorAll(s){return this.children.flatMap(c=>[...(c.matches(s)?[c]:[]),...c.querySelectorAll(s)]);}
  querySelector(s){return this.querySelectorAll(s)[0]||null;}
  focus(options){document.activeElement=this;this.focusOptions=options;} pause(){} load(){}
}
const nodes=new Map();const node=id=>{if(!nodes.has(id)){const n=new Element();n.id=id;nodes.set(id,n);}return nodes.get(id);};
document={body:new Element('body'),activeElement:null,getElementById:node,createElement:tag=>new Element(tag),addEventListener(){}};document.activeElement=document.body;
const context=vm.createContext({assert,Element,HTMLButtonElement:Element,HTMLAnchorElement:Element,document,
  window:{addEventListener(){}},location:{href:'http://127.0.0.1:8765/'},history:{replaceState(){}},URL,
  requestAnimationFrame:()=>0,setTimeout:()=>0,clearTimeout(){},fetch:()=>new Promise(()=>{})});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
context.fixtures=JSON.parse(process.argv[3]);
vm.runInContext(`
 const probe={seeks:[]};seekSource=seconds=>probe.seeks.push(seconds);
 const show=p=>{state.project=p;state.wordById=new Map(p.words.map(w=>[w.id,w]));renderTranscript();};
 const word=id=>$('transcript').querySelector('[data-word-id="'+id+'"]');
 const arrow=(id,key,shiftKey=false)=>onWordKeyDown({currentTarget:word(id),key,shiftKey,preventDefault(){}});
 show(fixtures.before);
`,context);
vm.runInContext(process.argv[2],context);
"""


@unittest.skipUnless(NODE, "Node is needed for isolated real renderer verification")
class TranscriptFocusTests(unittest.TestCase):
    def setUp(self):
        p=domain.new_project("focus-regression", "Synthetic keyboard continuity", {
            "duration":8.0,"name":"synthetic.wav","fps":25,"has_video":False})
        p=domain.set_transcript(p,[{"text":f"Word {i}","start":i+.1,"end":i+.9} for i in range(8)],{"model":"synthetic"})
        cut=domain.apply_edit(p,{"revision":p["revision"],"action":"cut","word_ids":[3,4]})
        restored=domain.apply_edit(cut,{"revision":cut["revision"],"action":"restore","word_ids":[3,4]})
        undone=domain.apply_edit(restored,{"revision":restored["revision"],"action":"undo"})
        redone=domain.apply_edit(undone,{"revision":undone["revision"],"action":"redo"})
        self.fixtures={k:domain.view_project(v) for k,v in {"before":p,"cut":cut,"restored":restored,"undone":undone,"redone":redone}.items()}

    def run_js(self, source):
        result=subprocess.run([NODE,"-e",HARNESS,str(APP),source,json.dumps(self.fixtures)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_keyboard_range_continues_after_cut_without_reseeking_or_scrolling(self):
        self.run_js("""
          chooseWord(3,false,true);arrow(3,'ArrowRight',true);
          assert.equal(document.activeElement,word(4));
          $('transcript').scrollTop=220;const seeks=probe.seeks.length;
          show(fixtures.cut);
          assert.equal(document.activeElement,word(4));
          assert.equal(document.activeElement.focusOptions.preventScroll,true);
          assert.equal($('transcript').scrollTop,220);
          assert.equal(probe.seeks.length,seeks,'Rendering cannot seek or restart media');
          arrow(4,'ArrowRight',true);
          assert.deepEqual([...state.selected],[3,4,5]);
          assert.equal(document.activeElement,word(5));
          assert.equal(probe.seeks.length,seeks,'Extending the range must not seek');
        """)

    def test_restore_undo_and_redo_keep_the_focused_source_anchor(self):
        self.run_js("""
          word(4).focus();
          for(const key of ['cut','restored','undone','redone']){
            show(fixtures[key]);assert.equal(document.activeElement,word(4),key);
          }
        """)

    def test_toolbar_caption_dialog_and_external_word_focus_are_not_hijacked(self):
        self.run_js("""
          for(const id of ['cut-selection','undo-edit','caption-textarea','dialog-input-0']){
            const target=$(id);target.focus();show(fixtures.cut);
            assert.equal(document.activeElement,target,id);
          }
          const external=new Element('button');external.className='word';external.dataset.wordId='4';external.focus();
          show(fixtures.before);assert.equal(document.activeElement,external);
        """)


if __name__=="__main__":
    unittest.main()
