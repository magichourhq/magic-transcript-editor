"""Actual app handlers for immediate paused previews and metadata seek races.

Synthetic domain views run in a JS VM. No server/browser/project is mutated.
"""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from magic_transcript_editor import domain


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
HARNESS = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
class Element {
  constructor(tag='div') {
    this.tagName=tag; this.listeners={}; this.children=[]; this.attributes={};
    this.dataset={}; this.value=''; this.hidden=false; this.paused=true; this._currentTime=0; this.seekWrites=[]; this.readyState=0;
    this.duration=8; this.scrollTop=0; this.classList={add(){},remove(){},toggle(){}};
  }
  get currentTime(){return this._currentTime;}
  set currentTime(value){this.seekWrites.push({value,ready:this.readyState});this._currentTime=value;}
  addEventListener(name, callback, options={}) { (this.listeners[name] ||= []).push({callback,once:Boolean(options.once)}); }
  emit(name) { for(const item of [...(this.listeners[name]||[])]) {
    if(item.once) this.listeners[name]=this.listeners[name].filter(existing=>existing!==item);
    item.callback({target:this});
  } }
  setAttribute(name,value){this.attributes[name]=String(value);} removeAttribute(name){delete this.attributes[name];}
  append(...children){this.children.push(...children);} replaceChildren(...children){this.children=children;}
  get firstChild(){return this.children[0];}
  querySelector(){return null;} querySelectorAll(){return [];} closest(){return null;}
  pause(){this.paused=true;} load(){this._currentTime=0;this.readyState=0;} focus(){} contains(){return false;}
}
const nodes=new Map(), node=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
const context=vm.createContext({assert,Element,HTMLButtonElement:Element,HTMLAnchorElement:Element,
  document:{getElementById:node,createElement:tag=>new Element(tag),addEventListener(){}},
  window:{addEventListener(){}},location:{href:'http://127.0.0.1:8765/'},history:{replaceState(){}},URL,
  fetch:()=>new Promise(()=>{}),requestAnimationFrame:()=>0,setTimeout:()=>0,clearTimeout(){}});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
context.fixtures=JSON.parse(process.argv[3]);
vm.runInContext(`
  const click=id=>$(id).emit('click');
  const decode=()=>{player.readyState=2;player.emit('loadeddata');};
  const openDecodedProject=project=>{setProject(project);decode();};
  const metadata=()=>{player.readyState=1;player.emit('loadedmetadata');};
  const noEarlySeek=()=>assert.ok(player.seekWrites.every(item=>item.ready>=2),JSON.stringify(player.seekWrites));
  const close=(actual,expected)=>assert.ok(Math.abs(actual-expected)<0.00001, actual+' != '+expected);
  const firstRetained=fixtures.prefix.ranges[0].source_start;
  const lastRetained=fixtures.suffix.ranges.at(-1).source_end;
`,context);
Promise.resolve(vm.runInContext('(async()=>{'+process.argv[2]+'})()',context))
 .catch(error=>{console.error(error);process.exitCode=1;});
"""


@unittest.skipUnless(NODE, "Node is only needed for isolated UI handler tests")
class ImmediatePreviewTests(unittest.TestCase):
    def setUp(self):
        before = domain.new_project("preview", "Synthetic preview test", {
            "name": "synthetic.mp4", "file": "source.mp4", "duration": 8, "fps": 25, "has_video": True})
        before = domain.set_transcript(before, [
            {"text": text, "start": start, "end": end}
            for text, start, end in (("First", .2, 1), ("second", 2, 3), ("third", 4.2, 5), ("last", 6.3, 7.3))
        ], {"model": "synthetic"})
        self.fixtures = {"before": domain.view_project(before)}
        for name, ids in (("prefix", [0, 1]), ("suffix", [2, 3]), ("all", [0, 1, 2, 3])):
            project = domain.apply_edit(before, {"revision": before["revision"], "action": "cut", "word_ids": ids})
            self.fixtures[name] = domain.view_project(project)

    def run_js(self, code):
        result = subprocess.run([NODE, "-e", HARNESS, str(ROOT / "magic_transcript_editor/static/app.js"), code, json.dumps(self.fixtures)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_paused_prefix_cut_seeks_retained_media_before_playing(self):
        self.run_js("""
          openDecodedProject(fixtures.before); seekSource(.2); assert.equal(player.paused,true);
          setProject(fixtures.prefix);
          close(player.currentTime,firstRetained); assert.equal(player.paused,true);
          assert.equal($('empty-edit').hidden,true);
        """)

    def test_paused_suffix_cut_shows_last_retained_frame(self):
        self.run_js("""
          openDecodedProject(fixtures.before); seekSource(6.3); setProject(fixtures.suffix);
          close(player.currentTime,lastRetained-1/25); assert.equal(player.paused,true);
        """)

    def test_last_frame_respects_fractional_frame_rate(self):
        self.run_js("""
          const suffix=JSON.parse(JSON.stringify(fixtures.suffix)); suffix.media.fps='30000/1001';
          openDecodedProject(fixtures.before); seekSource(6.3); setProject(suffix);
          close(player.currentTime,lastRetained-1001/30000);
        """)

    def test_paused_source_mode_does_not_jump_when_its_words_are_cut(self):
        self.run_js("""
          openDecodedProject(fixtures.before); click('mode-source'); seekSource(.2);
          setProject(fixtures.prefix);
          close(player.currentTime,.2); assert.equal($('mode-source').attributes['aria-pressed'],'true');
        """)

    def test_struck_word_click_seeks_source_and_current_edit_returns_to_retained(self):
        self.run_js("""
          openDecodedProject(fixtures.prefix); chooseWord(0);
          close(player.currentTime,.2); assert.equal($('mode-source').attributes['aria-pressed'],'true');
          assert.ok(state.selected.has(0)); click('mode-edit');
          close(player.currentTime,firstRetained); assert.equal($('mode-edit').attributes['aria-pressed'],'true');
        """)

    def test_retained_word_click_preserves_edit_mode_and_exact_source_time(self):
        self.run_js("""
          openDecodedProject(fixtures.prefix); chooseWord(2);
          close(player.currentTime,4.2); assert.equal($('mode-edit').attributes['aria-pressed'],'true');
        """)

    def test_all_cut_pauses_preserves_position_and_source_reveals_original(self):
        self.run_js("""
          openDecodedProject(fixtures.before); seekSource(4.5); player.paused=false;
          setProject(fixtures.all);
          assert.equal(player.paused,true); close(player.currentTime,4.5); assert.equal($('empty-edit').hidden,false);
          click('mode-source'); close(player.currentTime,4.5); assert.equal($('empty-edit').hidden,true);
          click('mode-edit'); close(player.currentTime,4.5); assert.equal($('empty-edit').hidden,false);
        """)

    def test_restoring_media_removes_empty_overlay_without_erasing_source_position(self):
        self.run_js("""
          openDecodedProject(fixtures.before); seekSource(4.5); setProject(fixtures.all);
          setProject({...fixtures.before,revision:fixtures.all.revision+1});
          assert.equal($('empty-edit').hidden,true); close(player.currentTime,4.5);
        """)

    def test_reopen_prefix_defers_seek_until_first_decoded_frame(self):
        self.run_js("""
          setProject({...fixtures.prefix,id:'reopened'}); close(player.currentTime,0); noEarlySeek();
          metadata(); close(player.currentTime,0); noEarlySeek();
          decode(); close(player.currentTime,firstRetained); noEarlySeek();
        """)

    def test_user_retained_word_seek_before_decode_is_not_overwritten(self):
        self.run_js("""
          setProject(fixtures.prefix); chooseWord(3); close(player.currentTime,0); noEarlySeek();
          metadata(); close(player.currentTime,0); noEarlySeek();
          decode(); close(player.currentTime,6.3); noEarlySeek();
        """)

    def test_user_struck_word_seek_before_decode_keeps_source_mode_and_position(self):
        self.run_js("""
          setProject(fixtures.prefix); chooseWord(0); metadata(); close(player.currentTime,0); noEarlySeek();
          decode(); close(player.currentTime,.2); noEarlySeek();
          assert.equal($('mode-source').attributes['aria-pressed'],'true');
        """)

    def test_latest_explicit_seek_wins_before_decode(self):
        self.run_js("""
          setProject(fixtures.prefix); chooseWord(2); chooseWord(3); metadata(); noEarlySeek();
          decode(); close(player.currentTime,6.3); noEarlySeek();
        """)

    def test_source_to_edit_toggle_before_decode_reconciles_queued_cut_word(self):
        self.run_js("""
          setProject(fixtures.prefix); chooseWord(0); click('mode-edit'); metadata(); noEarlySeek();
          decode(); close(player.currentTime,firstRetained); noEarlySeek();
          assert.equal($('mode-edit').attributes['aria-pressed'],'true');
        """)

    def test_old_media_callbacks_cannot_reset_a_new_projects_explicit_seek(self):
        self.run_js("""
          setProject(fixtures.before);
          const staleMetadata=[...(player.listeners.loadedmetadata||[])];
          const staleData=[...(player.listeners.loadeddata||[])];
          setProject({...fixtures.prefix,id:'another-source'}); chooseWord(2);
          for(const listener of staleMetadata)listener.callback({target:player});
          metadata(); noEarlySeek(); decode(); close(player.currentTime,4.2); noEarlySeek();
          for(const listener of staleData)listener.callback({target:player});
          close(player.currentTime,4.2);
        """)


if __name__ == "__main__":
    unittest.main()
