"""Cross-window caption recovery through the real UI handlers in an isolated VM.

The project revisions come from the real domain model using synthetic words.
No browser, server, interview project, or media file is changed by these tests.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from magic_transcript_editor import domain


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")
APP = Path(os.environ.get("MTE_CAPTION_TEST_APP", ROOT / "magic_transcript_editor/static/app.js"))

HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.listeners = {}; this.hidden = false; this.value = '';
    this.children = []; this.attributes = {}; this.dataset = {}; this.scrollTop = 0;
    this.classList = {add(){}, remove(){}, toggle(){}};
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  removeAttribute(name) { delete this.attributes[name]; }
  replaceChildren(...children) { this.children = children; }
  append(...children) { this.children.push(...children); }
  querySelectorAll() { return []; } querySelector() { return null; }
  pause() {} load() {} closest() { return null; } focus() { this.focused = true; }
}
const nodes = new Map();
const node = (id) => { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); };
const context = vm.createContext({
  assert, Element, HTMLButtonElement: Element, HTMLAnchorElement: Element,
  document: {getElementById: node, addEventListener(){}, createElement: (tag) => new Element(tag)},
  window: {addEventListener(){}}, location: {href: 'http://127.0.0.1:8765/'},
  history: {replaceState(){}}, URL,
  requestAnimationFrame: () => 0, setTimeout: () => 0, clearTimeout(){},
  fetch: () => new Promise(() => {}),
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
context.fixtures = JSON.parse(process.argv[3]);
vm.runInContext(`
  const probe = {requests:[], notices:[], toasts:[], jobs:[], tab:null};
  const descendants = (root) => root.children.flatMap((child) => [child, ...descendants(child)]);
  const byLabel = (label) => descendants($('captions-list')).find((node) => node.attributes['aria-label'] === label);
  const button = (label) => descendants($('captions-list')).find((node) => node.tagName === 'button' && node.textContent === label);
  const allText = () => descendants($('captions-list')).map((node) => node.textContent || '').join(' ');
  const fire = async (node, event = 'click') => {
    assert.ok(node, 'The requested caption control must be visible');
    assert.notEqual(node.disabled, true, 'The requested caption control must be enabled');
    return node.listeners[event]({target:node});
  };
  const enter = async (node, value) => { node.value = value; await fire(node, 'input'); };
  renderProject = () => renderCaptions(); renderProjects = () => {}; renderSelection = () => {};
  notify = (message) => probe.notices.push(message);
  toast = (message) => probe.toasts.push(message);
  switchTab = (tab) => { probe.tab = tab; };
  startJob = async (kind, url) => { probe.jobs.push({kind, url}); return true; };
  const response = (status, data) => ({status, ok:status >= 200 && status < 300, json:async () => data});
  const conflictServer = (project) => {
    fetch = async (url, options) => {
      probe.requests.push({url, method:options.method, body:options.body ? JSON.parse(options.body) : null});
      return options.method === 'POST'
        ? response(409, {message:'This project changed in another window.'})
        : response(200, {project});
    };
  };
  state.token = 'synthetic-token'; setProject(fixtures.before);
  const oldCue = fixtures.before.caption_cues[0];
  const draftText = 'A local caption draft that must survive';
  const makeDraft = async () => {
    await enter(byLabel('Caption 1 text'), draftText);
    await enter(byLabel('Caption 1 start in edited seconds'), '0.125');
    await enter(byLabel('Caption 1 end in edited seconds'), '3.750');
  };
`, context);
Promise.resolve(vm.runInContext('(async () => {' + process.argv[2] + '})()', context))
  .catch((error) => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(NODE, "Node is only needed for isolated UI handler verification")
class CaptionConflictTests(unittest.TestCase):
    def setUp(self):
        project = domain.new_project("caption-conflict", "Synthetic cross-window caption test", {
            "name": "synthetic.wav", "duration": 4, "fps": 25, "has_video": False})
        self.project = domain.set_transcript(project, [
            {"text": text, "start": index + .1, "end": index + .8, "speaker": "s1"}
            for index, text in enumerate(("Keep", "this", "caption", "draft"))
        ], {"model": "synthetic"})
        partial = domain.apply_edit(self.project, {
            "revision": self.project["revision"], "action": "cut", "word_ids": [2, 3]})
        empty = domain.apply_edit(self.project, {
            "revision": self.project["revision"], "action": "cut", "word_ids": [0, 1, 2, 3]})
        self.fixtures = {"before": domain.view_project(self.project),
                         "partial": domain.view_project(partial), "empty": domain.view_project(empty)}

    def run_js(self, source):
        result = subprocess.run([NODE, "-e", HARNESS, str(APP), source, json.dumps(self.fixtures)],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_conflict_preserves_visible_editable_draft_when_source_cue_disappears(self):
        self.run_js("""
          await makeDraft(); conflictServer(fixtures.partial);
          await fire(button('Save caption'));
          assert.equal(probe.requests.length, 2);
          assert.equal(probe.requests[0].body.revision, fixtures.before.revision);
          assert.equal(probe.requests[0].body.cue_id, oldCue.id);
          assert.equal(state.project.revision, fixtures.partial.revision);
          assert.ok(state.dirtyCaptions.has(oldCue.id));
          const orphanText = byLabel(`Draft ${oldCue.id} text`);
          assert.ok(orphanText, 'A failed stale save must leave a visible draft textarea');
          assert.equal(orphanText.value, draftText);
          assert.equal(byLabel(`Draft ${oldCue.id} start in previous edited seconds`).value, '0.125');
          assert.equal(byLabel(`Draft ${oldCue.id} end in previous edited seconds`).value, '3.750');
          assert.match(allText(), /source words changed in another window/i);
          assert.match(allText(), /restore.*media/i);
          assert.match(allText(), /Keep this caption draft/);
          await enter(orphanText, 'Still editable after the conflict');
          assert.equal(state.dirtyCaptions.get(oldCue.id).text, 'Still editable after the conflict');
          assert.equal(probe.requests.length, 2, 'Editing the orphan draft cannot silently save it');
        """)

    def test_all_cues_removed_still_show_the_draft_and_a_navigation_escape(self):
        self.run_js("""
          await makeDraft(); conflictServer(fixtures.empty);
          await fire(button('Save caption'));
          assert.equal(state.project.caption_cues.length, 0);
          assert.ok(byLabel(`Draft ${oldCue.id} text`));
          assert.equal(canReplaceProject('another-project'), false);
          const requests = probe.requests.length;
          await fire(button('Discard draft'));
          assert.equal(state.dirtyCaptions.size, 0);
          assert.equal(canReplaceProject('another-project'), true);
          assert.equal(button('Undo discard').focused, true);
          assert.equal(probe.requests.length, requests, 'Discard must not change saved media or captions');
          assert.equal(state.project.revision, fixtures.empty.revision);
          await fire(button('Undo discard'));
          assert.equal(state.dirtyCaptions.get(oldCue.id).text, draftText);
          assert.ok(byLabel(`Draft ${oldCue.id} text`));
        """)

    def test_legacy_draft_without_context_is_visible_and_keeps_its_exact_values(self):
        self.run_js("""
          state.dirtyCaptions.set(oldCue.id, {start:'', end:'9.1234', text:'Unsaved older draft'});
          setProject(fixtures.empty);
          assert.equal(byLabel(`Draft ${oldCue.id} text`).value, 'Unsaved older draft');
          assert.equal(byLabel(`Draft ${oldCue.id} start in previous edited seconds`).value, '');
          assert.equal(byLabel(`Draft ${oldCue.id} end in previous edited seconds`).value, '9.1234');
          assert.ok(allText().includes(`Caption anchors: ${oldCue.id}`));
          assert.equal(probe.requests.length, 0);
          await fire(button('Discard draft')); await fire(button('Undo discard'));
          assert.deepEqual(state.dirtyCaptions.get(oldCue.id), {start:'', end:'9.1234', text:'Unsaved older draft'});
        """)

    def test_discard_only_removes_its_own_draft_and_releases_export_guard(self):
        self.run_js("""
          await makeDraft(); conflictServer(fixtures.partial);
          await fire(button('Save caption'));
          await enter(byLabel('Caption 1 text'), 'A second draft on the current cue');
          const currentId = state.project.caption_cues[0].id;
          await fire(button('Discard draft'));
          assert.equal(state.dirtyCaptions.has(oldCue.id), false);
          assert.equal(state.dirtyCaptions.get(currentId).text, 'A second draft on the current cue');
          await $('export-project').listeners.click();
          assert.equal(probe.jobs.length, 0);
          await fire(button('Reset'));
          await $('export-project').listeners.click();
          assert.equal(probe.jobs.length, 1);
          assert.equal(probe.jobs[0].kind, 'export');
          assert.equal(state.project.revision, fixtures.partial.revision);
        """)

    def test_discard_then_undo_retains_other_drafts_and_does_not_overwrite_new_input(self):
        self.run_js("""
          await makeDraft(); conflictServer(fixtures.partial);
          await fire(button('Save caption'));
          await enter(byLabel('Caption 1 text'), 'Another current draft');
          const currentId = state.project.caption_cues[0].id;
          await fire(button('Discard draft'));
          state.dirtyCaptions.set(oldCue.id, {start:'0.2', end:'1.2', text:'A newer draft for the same anchors'});
          await fire(button('Undo discard'));
          assert.equal(state.dirtyCaptions.get(oldCue.id).text, 'A newer draft for the same anchors');
          assert.equal(state.dirtyCaptions.get(currentId).text, 'Another current draft');
          assert.equal(canReplaceProject('another-project'), false);
          assert.equal(probe.requests.length, 2);
        """)

    def test_restoring_the_same_source_cue_makes_the_draft_saveable_again(self):
        self.run_js("""
          await makeDraft(); conflictServer(fixtures.partial);
          await fire(button('Save caption'));
          const restored = {...fixtures.before, revision:fixtures.partial.revision + 1};
          setProject(restored);
          assert.equal(byLabel('Caption 1 text').value, draftText);
          assert.equal(button('Discard draft'), undefined);
          fetch = async (url, options) => {
            const body = JSON.parse(options.body); probe.requests.push({url, body});
            assert.equal(body.revision, restored.revision); assert.equal(body.cue_id, oldCue.id);
            return response(200, {project:{...restored, revision:restored.revision + 1,
              caption_cues:[{...oldCue, text:body.text, start:body.start, end:body.end, overridden:true}]}});
          };
          await fire(button('Save caption'));
          assert.equal(state.dirtyCaptions.size, 0);
          assert.equal(state.project.caption_cues[0].text, draftText);
        """)

    def test_newer_local_input_during_a_failed_save_is_not_overwritten(self):
        self.run_js("""
          await makeDraft(); let resolveSave;
          fetch = (url, options) => options.method === 'POST'
            ? new Promise((resolve) => { resolveSave = resolve; })
            : Promise.resolve(response(200, {project:fixtures.partial}));
          const saving = fire(button('Save caption'));
          await enter(byLabel('Caption 1 text'), 'Newer input typed while the save was pending');
          resolveSave(response(409, {message:'Revision changed'})); await saving;
          assert.equal(state.dirtyCaptions.get(oldCue.id).text, 'Newer input typed while the save was pending');
          assert.equal(byLabel(`Draft ${oldCue.id} text`).value, 'Newer input typed while the save was pending');
        """)


if __name__ == "__main__":
    unittest.main()
