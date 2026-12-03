"""Run the real UI handlers in an isolated JS VM. No browser or project writes.

Node is an optional development test tool, not an application requirement.
The DOM/API doubles keep this bounded to caption navigation and request races.
"""

import os
from pathlib import Path
import shutil
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
APP = Path(os.environ.get("MTE_CAPTION_TEST_APP", ROOT / "magic_transcript_editor/static/app.js"))

HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
class Element {
  constructor() {
    this.listeners = {}; this.hidden = false; this.value = '';
    this.dataset = {}; this.classList = {add(){}, remove(){}, toggle(){}};
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  setAttribute() {} removeAttribute() {} replaceChildren() {} append() {}
  querySelectorAll() { return []; } querySelector() { return null; }
  pause() {} load() {} closest() { return null; }
}
const nodes = new Map();
const node = (id) => { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); };
const requests = [];
class XMLHttpRequest {
  constructor() { this.listeners = {}; this.upload = new Element(); requests.push(this); }
  open(method, url) { this.method = method; this.url = url; }
  setRequestHeader() {}
  addEventListener(name, callback) { this.listeners[name] = callback; }
  send(file) { this.file = file; }
}
const context = vm.createContext({
  assert, Element, HTMLButtonElement: Element, HTMLAnchorElement: Element,
  document: {getElementById: node, addEventListener(){}, createElement: () => new Element()},
  window: {addEventListener(){}}, location: {href: 'http://127.0.0.1:8765/'},
  history: {replaceState(){}}, URL, XMLHttpRequest, requests,
  requestAnimationFrame: () => 0, setTimeout: () => 0, clearTimeout(){},
  fetch: () => new Promise(() => {}),
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
vm.runInContext(`
  const projectA = {id:'a', title:'Project A', duration:10, words:[], caption_cues:[]};
  const projectB = {id:'b', title:'Project B', duration:10, words:[], caption_cues:[]};
  const draft = {start:'1.000', end:'2.000', text:'Caption draft that must survive'};
  const probe = {requests:[], notices:[], toasts:[], tab:null, renders:0};
  renderProject = () => { probe.renders += 1; };
  renderProjects = () => {};
  notify = (message) => { probe.notices.push(message); $('notice').hidden = false; };
  toast = (message) => probe.toasts.push(message);
  switchTab = (tab) => { probe.tab = tab; };
  api = async (url) => { probe.requests.push(url); return {project:projectB}; };
  state.project = projectA; state.token = 'test-token'; state.projects = [projectA];
`, context);
Promise.resolve(vm.runInContext('(async () => {' + process.argv[2] + '})()', context))
  .catch((error) => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(NODE, "Node is needed only for the isolated UI regression tests")
class CaptionDraftNavigationTests(unittest.TestCase):
    def run_js(self, source):
        result = subprocess.run([NODE, "-e", HARNESS, str(APP), source],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_open_another_project_keeps_drafts_without_fetching(self):
        self.run_js("""
          state.dirtyCaptions.set('cue-a', draft);
          await openProject('b');
          assert.equal(state.project.id, 'a');
          assert.deepEqual(state.dirtyCaptions.get('cue-a'), draft);
          assert.equal(probe.requests.length, 0);
          assert.equal(probe.tab, 'captions');
          assert.match(probe.notices.at(-1), /Save or reset/);
        """)

    def test_media_and_portable_import_keep_drafts_without_uploading(self):
        for portable in (False, True):
            with self.subTest(portable=portable):
                self.run_js("""
                  state.dirtyCaptions.set('cue-a', draft);
                  $('media-input').value = 'selected'; $('project-input').value = 'selected';
                  uploadFile({name:'example.mp4'}, PORTABLE);
                  assert.equal(requests.length, 0);
                  assert.equal(state.project.id, 'a');
                  assert.deepEqual(state.dirtyCaptions.get('cue-a'), draft);
                  assert.equal($('media-input').value, '');
                  assert.equal($('project-input').value, '');
                  assert.equal(probe.tab, 'captions');
                """.replace("PORTABLE", str(portable).lower()))

    def test_same_project_refresh_keeps_caption_drafts(self):
        self.run_js("""
          state.dirtyCaptions.set('cue-a', draft);
          setProject({...projectA, revision:2});
          assert.equal(state.project.revision, 2);
          assert.deepEqual(state.dirtyCaptions.get('cue-a'), draft);
          assert.equal(probe.renders, 1);
          assert.equal(probe.notices.length, 0);
        """)

    def test_draft_started_during_project_fetch_survives_response(self):
        self.run_js("""
          let resolveProject;
          api = () => new Promise((resolve) => { resolveProject = resolve; });
          const opening = openProject('b');
          state.dirtyCaptions.set('cue-a', draft);
          resolveProject({project:projectB});
          await opening;
          assert.equal(state.project.id, 'a');
          assert.deepEqual(state.dirtyCaptions.get('cue-a'), draft);
          assert.ok(state.projects.some((project) => project.id === 'b'));
          assert.equal(probe.tab, 'captions');
        """)

    def test_draft_started_during_import_survives_and_import_stays_in_library(self):
        self.run_js("""
          uploadFile({name:'example.mp4'});
          assert.equal(requests.length, 1);
          state.dirtyCaptions.set('cue-a', draft);
          const request = requests[0];
          request.status = 201; request.responseText = JSON.stringify({project:projectB});
          request.listeners.load();
          assert.equal(state.upload, null);
          assert.equal(state.project.id, 'a');
          assert.deepEqual(state.dirtyCaptions.get('cue-a'), draft);
          assert.ok(state.projects.some((project) => project.id === 'b'));
          assert.equal($('notice').hidden, false);
          assert.equal(probe.toasts.length, 0);
          assert.equal(probe.tab, 'captions');
        """)

    def test_navigation_and_import_work_after_drafts_saved_or_reset(self):
        self.run_js("""
          state.dirtyCaptions.set('cue-a', draft);
          state.dirtyCaptions.delete('cue-a');
          await openProject('b');
          assert.equal(probe.requests.length, 1);
          assert.equal(state.project.id, 'b');
          uploadFile({name:'another.mp4'});
          assert.equal(requests.length, 1);
          assert.equal(requests[0].file.name, 'another.mp4');
        """)


if __name__ == "__main__":
    unittest.main()
