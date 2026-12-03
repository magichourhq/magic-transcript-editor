"""Actual document keyboard handler with a minimal DOM selector model."""
import json
from pathlib import Path
import subprocess
import unittest

from tests import test_immediate_preview as immediate

ROOT=Path(__file__).resolve().parents[1]
HARNESS=immediate.HARNESS.replace('const nodes=new Map()', 'const documentListeners={};const nodes=new Map()')
HARNESS=HARNESS.replace('HTMLButtonElement:Element,HTMLAnchorElement:Element',
                        'HTMLButtonElement:class Button extends Element{},HTMLAnchorElement:class Anchor extends Element{}')
HARNESS=HARNESS.replace('document:{getElementById:node,createElement:tag=>new Element(tag),addEventListener(){}}',
                        'document:{getElementById:node,createElement:tag=>new Element(tag),listeners:documentListeners,addEventListener(type,callback){(documentListeners[type]||=[]).push(callback);}}')
SETUP=r"""
Element.prototype.closest=function(selector){
  for(let node=this;node;node=node.parentElement){
    for(const rule of selector.split(',').map(value=>value.trim())){
      const match=rule.match(/^([a-z]+)?(?:\[([a-z-]+)(?:=([^\]]+))?\])?$/i);
      if(match){
        if(match[1]&&String(node.tagName).toLowerCase()!==match[1].toLowerCase())continue;
        if(match[2]&&!(match[2] in node.attributes))continue;
        if(match[3]&&node.attributes[match[2]]!==match[3].replace(/^['"]|['"]$/g,''))continue;
        return node;
      }
    }
  }
  return null;
};
const target=(tag,attributes={},parent=null)=>{const node=new Element(tag);node.attributes=attributes;node.parentElement=parent;return node;};
openDecodedProject(fixtures.before);state.selected=new Set([1]);
const calls={play:0,pause:0,cut:0,correct:0,restore:0};
playMedia=async()=>{calls.play++;};player.pause=()=>{calls.pause++;player.paused=true;};
cutSelection=()=>{calls.cut++;};correctDialog=()=>{calls.correct++;};restoreSelection=()=>{calls.restore++;};
const dispatch=(node,key)=>{
 const event={target:node,key,ctrlKey:false,metaKey:false,shiftKey:false,altKey:false,prevented:false,preventDefault(){this.prevented=true;}};
 for(const listener of document.listeners.keydown||[])listener(event);
 return event;
};
const noActions=()=>assert.deepEqual(calls,{play:0,pause:0,cut:0,correct:0,restore:0});
"""


@unittest.skipUnless(immediate.NODE,'Node required for actual-handler isolation')
class NativeMediaKeyboardTests(unittest.TestCase):
    def setUp(self):
        fixture=immediate.ImmediatePreviewTests();fixture.setUp();self.fixtures=fixture.fixtures

    def run_js(self,code):
        result=subprocess.run([immediate.NODE,'-e',HARNESS,str(ROOT/'magic_transcript_editor/static/app.js'),
                               SETUP+code,json.dumps(self.fixtures)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_video_native_controls_keep_space_delete_and_c(self):
        self.run_js("""
          const video=target('video',{controls:''});
          for(const key of [' ','Delete','Backspace','c','C'])assert.equal(dispatch(video,key).prevented,false);
          noActions();
        """)

    def test_audio_native_controls_keep_space_delete_and_c(self):
        self.run_js("""
          const audio=target('audio',{controls:''});
          for(const key of [' ','Delete','c'])assert.equal(dispatch(audio,key).prevented,false);
          noActions();
        """)

    def test_descendant_of_native_controls_keeps_shortcuts(self):
        self.run_js("""
          const child=target('span',{},target('video',{controls:''}));
          for(const key of [' ','Delete','c'])assert.equal(dispatch(child,key).prevented,false);
          noActions();
        """)

    def test_body_space_still_plays_main_preview(self):
        self.run_js("""
          assert.equal(dispatch(target('body'),' ').prevented,true);
          assert.equal(calls.play,1);assert.equal(calls.pause,0);
        """)

    def test_body_space_still_pauses_main_preview(self):
        self.run_js("""
          player.paused=false;assert.equal(dispatch(target('body'),' ').prevented,true);
          assert.equal(calls.pause,1);assert.equal(calls.play,0);
        """)

    def test_typing_fields_leave_space_delete_and_c_to_text_editing(self):
        self.run_js("""
          for(const node of [target('input'),target('textarea'),target('select'),target('span',{},target('div',{contenteditable:'true'}))])
            for(const key of [' ','Delete','c'])assert.equal(dispatch(node,key).prevented,false);
          noActions();
        """)

    def test_video_without_native_controls_keeps_app_shortcut(self):
        self.run_js("""
          assert.equal(dispatch(target('video'),' ').prevented,true);assert.equal(calls.play,1);
        """)

    def test_body_selection_shortcuts_still_cut_and_correct(self):
        self.run_js("""
          assert.equal(dispatch(target('body'),'Delete').prevented,true);
          assert.equal(dispatch(target('body'),'c').prevented,true);
          assert.equal(calls.cut,1);assert.equal(calls.correct,1);
        """)


if __name__=='__main__':unittest.main()
