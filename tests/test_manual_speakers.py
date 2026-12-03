"""Manual speaker truth on synthetic words and isolated real UI handlers.

No ASR, native browser, real project or media mutation is involved.
"""

import copy
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from magic_transcript_editor import domain


ROOT = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


class ManualSpeakerTests(unittest.TestCase):
    def setUp(self):
        self.media = {"name": "synthetic.wav", "duration": 4, "fps": 25, "has_video": False}
        self.words = [
            {"text": text, "start": index + .1, "end": index + .8, "speaker": "s1"}
            for index, text in enumerate(("Hello", "from", "two", "people"))
        ]
        self.empty = domain.new_project("manual-speakers", "Synthetic manual speaker test", self.media)
        self.project = domain.set_transcript(self.empty, self.words, {"status": "complete", "model": "synthetic"})

    def edit(self, project, action, **args):
        return domain.apply_edit(project, {"revision": project["revision"], "action": action, **args})

    def test_default_recognized_words_are_unassigned(self):
        view = domain.view_project(self.project)
        self.assertEqual(view["speakers"], {"s1": "Unassigned", "s2": "Speaker 1", "s3": "Speaker 2"})
        self.assertEqual([view["speakers"][word["speaker"]] for word in view["words"]], ["Unassigned"] * 4)
        self.assertEqual(self.project["edits"]["assignments"], {})
        # An absent speaker field follows the same s1 path as recognizer output.
        omitted = [{key: value for key, value in word.items() if key != "speaker"} for word in self.words]
        project = domain.set_transcript(self.empty, omitted, {"model": "synthetic"})
        self.assertTrue(all(word["speaker"] == "s1" for word in project["words"]))

    def test_naming_manual_slots_does_not_assign_words(self):
        named = self.edit(self.project, "rename_speaker", speaker="s2", name="Nikola")
        named = self.edit(named, "rename_speaker", speaker="s3", name="Richard")
        view = domain.view_project(named)
        self.assertEqual(view["speakers"]["s1"], "Unassigned")
        self.assertTrue(all(word["speaker"] == "s1" for word in view["words"]))
        self.assertEqual(named["words"], self.project["words"])
        self.assertEqual(view["ranges"], domain.view_project(self.project)["ranges"])
        assigned = self.edit(named, "assign_speaker", word_ids=[0, 1], speaker="s2")
        self.assertEqual([word["speaker"] for word in domain.view_project(assigned)["words"]], ["s2", "s2", "s1", "s1"])
        self.assertEqual(assigned["words"], self.project["words"])
        undone = self.edit(assigned, "undo")
        self.assertEqual(undone["edits"], named["edits"])
        self.assertEqual(self.edit(undone, "redo")["edits"], assigned["edits"])

    def test_new_speaker_and_assignment_survive_reopen_and_undo(self):
        extra = self.edit(self.project, "rename_speaker", speaker="s4", name="Zoë")
        assigned = self.edit(extra, "assign_speaker", word_ids=[2, 3], speaker="s4")
        with tempfile.TemporaryDirectory(prefix="mte-manual-speakers-") as temporary:
            store = domain.ProjectStore(Path(temporary))
            store.save(assigned)
            reopened = store.load(assigned["id"])
        self.assertEqual(reopened, assigned)
        undone_assignment = self.edit(reopened, "undo")
        self.assertEqual(undone_assignment["edits"], extra["edits"])
        undone_name = self.edit(undone_assignment, "undo")
        self.assertEqual(undone_name["edits"], self.project["edits"])
        self.assertEqual(self.edit(self.edit(undone_name, "redo"), "redo")["edits"], assigned["edits"])

    def test_legacy_speaker_maps_are_loaded_unchanged(self):
        for labels in ({"s1": "Speaker 1", "s2": "Speaker 2"}, {"s1": "Richard", "s2": "Nikola"}):
            with self.subTest(labels=labels):
                legacy = copy.deepcopy(self.project)
                legacy["edits"]["speakers"] = labels.copy()
                legacy = self.edit(legacy, "assign_speaker", word_ids=[0], speaker="s2")
                before = copy.deepcopy(legacy)
                with tempfile.TemporaryDirectory(prefix="mte-legacy-speakers-") as temporary:
                    store = domain.ProjectStore(Path(temporary))
                    store.save(legacy)
                    reopened = store.load(legacy["id"])
                self.assertEqual(reopened, before)
                self.assertEqual(domain.view_project(reopened)["speakers"], labels)
                self.assertEqual(self.edit(reopened, "undo")["edits"]["speakers"], labels)


HARNESS = r"""
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const elements = [];
class Element {
  constructor(tag = 'div') {
    this.tagName = tag; this.listeners = {}; this.hidden = false; this.value = '';
    this.children = []; this.attributes = {}; this.dataset = {};
    this.classList = {add(){}, remove(){}, toggle(){}}; elements.push(this);
  }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  setAttribute(name, value) { this.attributes[name] = value; }
  removeAttribute(name) { delete this.attributes[name]; }
  replaceChildren(...children) { this.children = children; }
  append(...children) { this.children.push(...children); }
  querySelectorAll() { return []; } querySelector() { return null; }
  pause() {} load() {} closest() { return null; }
  focus() { this.focused = true; } select() { this.selected = true; }
}
const nodes = new Map();
const node = (id) => { if (!nodes.has(id)) nodes.set(id, new Element()); return nodes.get(id); };
const context = vm.createContext({
  assert, Element, HTMLButtonElement: Element, HTMLAnchorElement: Element, elements,
  document: {getElementById: node, addEventListener(){}, createElement: (tag) => new Element(tag)},
  window: {addEventListener(){}}, location: {href: 'http://127.0.0.1:8765/'},
  history: {replaceState(){}}, URL,
  requestAnimationFrame: () => 0, setTimeout: () => 0, clearTimeout(){},
  fetch: () => new Promise(() => {}),
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
vm.runInContext(`
  const probe = {fields:[], edits:[], toasts:[]};
  dialog = (options) => { probe.dialog = options; options.build(); };
  field = (label, options) => {
    const input = new Element('input'); input.value = options.value;
    probe.fields.push({label, options, input}); return input;
  };
  edit = async (action, args) => {
    probe.edits.push({action, ...args}); state.project.speakers[args.speaker] = args.name; return true;
  };
  toast = (message) => probe.toasts.push(message);
  state.project = {speakers:{s1:'Unassigned', s2:'Speaker 1', s3:'Speaker 2'}};
  const addButton = () => elements.find((node) => node.tagName === 'button' && node.textContent === 'Add speaker');
`, context);
Promise.resolve(vm.runInContext('(async () => {' + process.argv[2] + '})()', context))
  .catch((error) => { console.error(error); process.exitCode = 1; });
"""


@unittest.skipUnless(NODE, "Node is only needed for isolated UI handler verification")
class ManualSpeakerUiTests(unittest.TestCase):
    def run_js(self, source):
        result = subprocess.run([NODE, "-e", HARNESS, str(ROOT / "magic_transcript_editor/static/app.js"), source],
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_default_unassigned_label_is_read_only_and_manual_names_save(self):
        self.run_js("""
          speakerDialog();
          assert.match(probe.dialog.description, /Recognition does not identify/);
          assert.equal(probe.fields[0].label, 'Unassigned speech');
          assert.equal(probe.fields[0].input.readOnly, true);
          assert.equal(probe.fields[0].input.attributes['aria-readonly'], 'true');
          assert.equal(probe.fields[1].label, 'Speaker 1 name');
          probe.fields[1].input.value = '  Nikola  ';
          assert.equal(await probe.dialog.onSubmit(), true);
          assert.deepEqual(probe.edits, [{action:'rename_speaker', speaker:'s2', name:'Nikola'}]);
          assert.equal(state.project.speakers.s1, 'Unassigned');
        """)

    def test_add_speaker_appends_accessible_field_and_persists_through_existing_action(self):
        self.run_js("""
          speakerDialog();
          const button = addButton();
          assert.equal(button.type, 'button'); assert.equal(button.disabled, false);
          button.listeners.click();
          assert.equal(probe.fields.at(-1).label, 'Speaker 3 name');
          assert.equal(probe.fields.at(-1).input.focused, true);
          assert.equal(probe.fields.at(-1).input.selected, true);
          probe.fields.at(-1).input.value = 'Zoë';
          assert.equal(await probe.dialog.onSubmit(), true);
          assert.deepEqual(probe.edits, [{action:'rename_speaker', speaker:'s4', name:'Zoë'}]);
          assert.equal(state.project.speakers.s4, 'Zoë');
        """)

    def test_legacy_first_speaker_stays_editable_and_ids_are_not_rewritten(self):
        self.run_js("""
          state.project.speakers = {s1:'Richard', s2:'Nikola', s4:'Guest'};
          speakerDialog();
          assert.equal(probe.fields[0].label, 'Speaker 1 name');
          assert.equal(probe.fields[0].input.readOnly, false);
          probe.fields[0].input.value = 'Richard Stallman';
          addButton().listeners.click(); probe.fields.at(-1).input.value = 'Interpreter';
          await probe.dialog.onSubmit();
          assert.deepEqual(probe.edits, [
            {action:'rename_speaker', speaker:'s1', name:'Richard Stallman'},
            {action:'rename_speaker', speaker:'s3', name:'Interpreter'}
          ]);
        """)

    def test_all_slots_disable_add_and_invalid_names_do_not_partially_save(self):
        self.run_js("""
          state.project.speakers = Object.fromEntries(Array.from({length:99}, (_, index) => [`s${index + 1}`, `Person ${index + 1}`]));
          speakerDialog(); assert.equal(addButton().disabled, true);
          const before = probe.fields.length; addButton().listeners.click();
          assert.equal(probe.fields.length, before);
          probe.fields[0].input.value = 'Valid changed name'; probe.fields[1].input.value = '  ';
          await assert.rejects(probe.dialog.onSubmit(), /1 to 100 characters/);
          assert.equal(probe.edits.length, 0);
        """)

    def test_cancel_does_not_create_added_speaker(self):
        self.run_js("""
          speakerDialog(); addButton().listeners.click();
          assert.equal(probe.fields.length, 4);
          assert.equal(probe.edits.length, 0);
          assert.deepEqual(Object.keys(state.project.speakers), ['s1', 's2', 's3']);
        """)


if __name__ == "__main__":
    unittest.main()
