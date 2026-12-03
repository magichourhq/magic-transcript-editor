"""Actual renderer byte tests with an instrumented DOM double, no server writes.

Defaults to actual app.js. During proposal review only, set MTE_RENDER_TEST_APP
to the proposed file. These semantic/mutation checks do not measure native speed.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from magic_transcript_editor import domain

ROOT = Path(__file__).resolve().parents[1]
APP = Path(os.environ.get("MTE_RENDER_TEST_APP", ROOT / "magic_transcript_editor/static/app.js"))
NODE = shutil.which("node")

HARNESS = r"""
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict');
let document;
class Element {
  constructor(tag='div'){
    this.tagName=tag;this.children=[];this.parentElement=null;this.dataset={};this.attributes={};this.listeners={};this.scrollTop=0;
    this._className='';this._textContent='';this._title='';this.writes=[];
    this.classList={add:c=>this.toggle(c,true),remove:c=>this.toggle(c,false),toggle:(c,v)=>this.toggle(c,v),contains:c=>this._className.split(/\s+/).includes(c)};
  }
  get className(){return this._className;}set className(value){this.writes.push(['className',value]);this._className=value;}
  get textContent(){return this._textContent;}set textContent(value){this.writes.push(['textContent',value]);this._textContent=value;}
  get title(){return this._title;}set title(value){this.writes.push(['title',value]);this._title=value;}
  toggle(c,v){const s=new Set(this._className.split(/\s+/).filter(Boolean));if(v??!s.has(c))s.add(c);else s.delete(c);this.className=[...s].join(' ');}
  addEventListener(type,fn){(this.listeners[type]||=[]).push(fn);}
  emit(type,event){for(const fn of this.listeners[type]||[])fn({currentTarget:this,target:this,...event});}
  setAttribute(name,value){this.writes.push([name,String(value)]);this.attributes[name]=String(value);}
  removeAttribute(name){this.writes.push(['remove',name]);delete this.attributes[name];}
  getAttribute(name){return this.attributes[name]??null;}
  append(...nodes){for(const n of nodes){n.parentElement=this;this.children.push(n);}}
  get firstChild(){return this.children[0]||null;}
  replaceChildren(...nodes){if(document.activeElement!==this && this.contains(document.activeElement))document.activeElement=document.body;for(const n of this.children)n.parentElement=null;this.children=[];this.append(...nodes);}
  contains(node){for(let n=node;n;n=n.parentElement)if(n===this)return true;return false;}
  matches(selector){
    if(selector.startsWith('[data-word-id='))return String(this.dataset.wordId)===selector.match(/"([0-9]+)"/)[1];
    if(selector.startsWith('.'))return selector.slice(1).split('.').every(c=>this.classList.contains(c));
    return false;
  }
  closest(s){for(let n=this;n;n=n.parentElement)if(n.matches(s))return n;return null;}
  querySelectorAll(s){return this.children.flatMap(c=>[...(c.matches(s)?[c]:[]),...c.querySelectorAll(s)]);}
  querySelector(s){return this.querySelectorAll(s)[0]||null;}
  focus(options){document.activeElement=this;this.focusOptions=options;}pause(){}load(){}
}
const nodes=new Map(),node=id=>{if(!nodes.has(id)){const n=new Element();n.id=id;nodes.set(id,n);}return nodes.get(id);};
document={body:new Element('body'),activeElement:null,getElementById:node,createElement:tag=>new Element(tag),addEventListener(){}};document.activeElement=document.body;
const context=vm.createContext({assert,Element,HTMLButtonElement:Element,HTMLAnchorElement:Element,document,
  window:{addEventListener(){}},location:{href:'http://127.0.0.1:8765/'},history:{replaceState(){}},URL,
  requestAnimationFrame:()=>0,setTimeout:()=>0,clearTimeout(){},fetch:()=>new Promise(()=>{})});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
context.fixtures=JSON.parse(process.argv[3]);
vm.runInContext(`
 const probe={seeks:[]};seekSource=seconds=>probe.seeks.push(seconds);
 const copy=p=>JSON.parse(JSON.stringify(p));
 const show=p=>{state.project=p;state.wordById=new Map(p.words.map(w=>[w.id,w]));state.selected=new Set([...state.selected].filter(id=>state.wordById.has(id)));renderTranscript();renderSelection();};
 const word=id=>$('transcript').querySelector('[data-word-id="'+id+'"]');
 const allWords=()=>$('transcript').querySelectorAll('.word');
 const clearWrites=()=>allWords().forEach(n=>n.writes=[]);
 const changedWords=()=>Array.from(allWords()).filter(n=>n.writes.length).map(n=>Number(n.dataset.wordId));
 show(fixtures.before);
`,context);
Promise.resolve(vm.runInContext('(async()=>{'+process.argv[2]+'})()',context)).catch(error=>{console.error(error);process.exitCode=1;});
"""


@unittest.skipUnless(NODE, "Node is needed for isolated renderer tests")
class TranscriptRenderReuseTests(unittest.TestCase):
    def setUp(self):
        p = domain.new_project("render", "Synthetic render ownership", {
            "duration": 8.0, "name": "synthetic.wav", "fps": 25, "has_video": False})
        p = domain.set_transcript(p, [{"text": f"Word{i}", "start": i + .1, "end": i + .9} for i in range(8)], {"model": "synthetic"})
        cut = domain.apply_edit(p, {"revision": p["revision"], "action": "cut", "word_ids": [3, 4]})
        correction = domain.apply_edit(p, {"revision": p["revision"], "action": "correct", "word_ids": [3, 4], "text": "Combined"})
        self.fixtures = {"before": domain.view_project(p), "cut": domain.view_project(cut), "correction": domain.view_project(correction)}

    def run_js(self, code):
        result = subprocess.run([NODE, "-e", HARNESS, str(APP), code, json.dumps(self.fixtures)], capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_cut_reuses_nodes_listeners_focus_current_selection_and_scroll(self):
        self.run_js("""
          chooseWord(3);selectRange(3,4);word(4).focus();$('transcript').scrollTop=220;
          state.currentWord=3;word(3).classList.add('current');
          const old=allWords(),listener=word(4).listeners.click[0],seeks=probe.seeks.length;clearWrites();
          show(copy(fixtures.cut));
          allWords().forEach((node,index)=>assert.ok(node===old[index],'same source word must retain its button'));
          assert.equal(word(4).listeners.click.length,1);assert.equal(word(4).listeners.click[0],listener);
          assert.equal(document.activeElement,old[4]);assert.equal($('transcript').scrollTop,220);
          assert.equal(state.currentWord,3);assert.equal(word(3).classList.contains('current'),true);
          assert.equal(word(3).classList.contains('selected'),true);assert.equal(word(4).getAttribute('aria-pressed'),'true');
          assert.equal(word(3).classList.contains('cut'),true);assert.match(word(3).title,/cut from media/);
          assert.match(word(3).getAttribute('aria-label'),/cut from media/);assert.equal(probe.seeks.length,seeks);
          assert.deepEqual(changedWords(),[3,4]);
        """)

    def test_unchanged_selection_and_editing_controls_do_not_rewrite_word_dom(self):
        self.run_js("""
          chooseWord(3);clearWrites();
          for(let i=0;i<10;i++){state.editing=i%2===0;renderSelection();}
          assert.deepEqual(changedWords(),[]);
          state.editing=false;renderSelection();assert.equal($('cut-selection').disabled,false);
        """)

    def test_selection_delta_updates_only_added_and_removed_anchors(self):
        self.run_js("""
          chooseWord(3);clearWrites();chooseWord(4,false,false);
          assert.deepEqual(changedWords(),[3,4]);assert.equal(word(3).getAttribute('aria-pressed'),'false');
          assert.equal(word(4).getAttribute('aria-pressed'),'true');assert.equal(word(3).classList.contains('selected'),false);
          clearWrites();renderSelection();assert.deepEqual(changedWords(),[]);
        """)

    def test_correction_empty_anchor_keeps_original_timing_and_fresh_group_selection(self):
        self.run_js("""
          const old=allWords();show(copy(fixtures.correction));
          allWords().forEach((node,index)=>assert.ok(node===old[index],'correction must retain source anchors'));
          assert.equal(word(3).textContent,'Combined');assert.equal(word(4).textContent,'');
          assert.equal(word(4).classList.contains('empty-anchor'),true);
          assert.match(word(4).getAttribute('aria-label'),/Corrected word anchor/);assert.match(word(4).title,/originally/);
          const anchors=state.project.words.map(w=>[w.id,w.start,w.end]);
          word(4).emit('click',{detail:0,shiftKey:false});assert.deepEqual([...state.selected],[3,4]);
          assert.equal(probe.seeks.at(-1),fixtures.correction.words[4].start);
          assert.deepEqual(state.project.words.map(w=>[w.id,w.start,w.end]),anchors);
          show(copy(fixtures.before));assert.equal(word(4),old[4]);assert.equal(word(4).classList.contains('empty-anchor'),false);
          assert.equal(word(4).textContent,'Word4');
        """)

    def test_changed_warning_contents_update_title_and_classes_without_rebuild(self):
        self.run_js("""
          const old=word(4),p=copy(fixtures.before);p.words[4].timing_warnings=['Timing review A'];p.words[4].assembly_warnings=['Join A'];show(p);
          assert.equal(word(4),old);assert.match(word(4).title,/Timing review A/);assert.match(word(4).title,/Join A/);
          assert.equal(word(4).classList.contains('timing-warning'),true);assert.equal(word(4).classList.contains('assembly-warning'),true);
          p.words[4].timing_warnings[0]='Timing review B';p.words[4].assembly_warnings=[];show(p);
          assert.equal(word(4),old);assert.match(word(4).title,/Timing review B/);assert.doesNotMatch(word(4).title,/Join A/);
          assert.equal(word(4).classList.contains('assembly-warning'),false);
        """)

    def test_structural_changes_force_rebuild_and_keep_focused_source_id(self):
        self.run_js("""
          const changes=[p=>p.id='another-project',p=>p.words.reverse(),p=>p.words[4].start+=.01,
            p=>p.words[4].end-=.01,p=>p.words[4].speaker='s2',p=>p.speakers.s1='Renamed',
            p=>p.speakers={s2:'Second',...p.speakers}];
          for(const change of changes){show(copy(fixtures.before));const old=word(4);old.focus();$('transcript').scrollTop=180;
            const p=copy(fixtures.before);change(p);show(p);assert.notEqual(word(4),old);
            assert.equal(document.activeElement,word(4));assert.equal($('transcript').scrollTop,180);}
        """)

    def test_project_ids_cannot_reuse_stale_nodes_and_repeated_views_add_no_listeners(self):
        self.run_js("""
          const old=word(3),other=copy(fixtures.before);other.id='other';other.words[3].text='Other project';show(other);
          assert.notEqual(word(3),old);const fresh=word(3);
          for(let i=0;i<30;i++)show(copy(other));assert.equal(word(3),fresh);
          for(const event of ['click','keydown','pointerdown'])assert.equal(fresh.listeners[event].length,1);
          fresh.emit('click',{detail:0,shiftKey:false});assert.equal(selectionText(),'Other project');
          assert.equal(word(3).textContent,'Other project');
        """)

    def test_structure_snapshot_cannot_alias_mutated_input_words_or_speaker_labels(self):
        self.run_js("""
          const p=copy(fixtures.before);show(p);let old=word(4);
          p.words[4].start+=.01;show(p);assert.ok(word(4)!==old,'in-place timing change must rebuild');
          old=word(4);p.speakers.s1='Another label';show(p);assert.ok(word(4)!==old,'in-place speaker rename must rebuild');
        """)

    def test_empty_transcript_and_external_toolbar_focus_do_not_leave_stale_cache(self):
        self.run_js("""
          const external=$('correct-text');external.focus();show(copy(fixtures.cut));assert.equal(document.activeElement,external);
          const old=word(3),empty=copy(fixtures.before);empty.words=[];show(empty);assert.equal(allWords().length,0);
          renderSelection();show(copy(fixtures.before));assert.notEqual(word(3),old);assert.equal(allWords().length,8);
        """)

    def test_caption_draft_project_guard_still_prevents_replacement(self):
        self.run_js("""
          const old=word(3);state.dirtyCaptions.set('cue',{text:'Unsaved caption'});
          const other=copy(fixtures.before);other.id='other';assert.equal(setProject(other),false);
          assert.equal(state.project.id,fixtures.before.id);assert.equal(word(3),old);
          assert.equal(state.dirtyCaptions.get('cue').text,'Unsaved caption');
        """)

    def test_full_4239_word_view_updates_one_cut_without_recreating_or_rewriting_others(self):
        self.run_js("""
          const p=copy(fixtures.before);p.id='full';p.words=Array.from({length:4239},(_,id)=>({...p.words[0],id,start:id,end:id+.8,text:'W'+id}));
          show(p);const old=allWords();clearWrites();const changed=copy(p);changed.words[2000].cut=true;show(changed);
          assert.equal(allWords().length,4239);allWords().forEach((node,index)=>assert.ok(node===old[index],'word '+index+' must retain its button'));
          assert.deepEqual(changedWords(),[2000]);clearWrites();show(copy(changed));assert.deepEqual(changedWords(),[]);
        """)


if __name__ == '__main__': unittest.main()
