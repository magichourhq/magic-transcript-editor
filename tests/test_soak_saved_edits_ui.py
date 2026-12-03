"""Harness checks only; no browser time, inference or endurance pass is implied."""

import copy
from datetime import datetime, timezone
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from magic_transcript_editor import domain
from scripts import soak_saved_edits_ui as soak


class SoakHarnessTests(unittest.TestCase):
    def fixture(self):
        media = {"name": "owned-test.mp4", "file": "source.mp4", "duration": 8., "fps": 25.,
                 "width": 160, "height": 90, "has_video": True, "sha256": "0" * 64}
        project = domain.new_project("owned-test", "Harness only", media)
        words = [{"id": i, "index": i, "text": text, "original": text,
                  "start": i + .1, "end": i + .9, "speaker": "s2"}
                 for i, text in enumerate(["Alpha", "beta", "gamma", "delta", "five", "six", "seven", "eight"])]
        project = domain.set_transcript(project, words, {"status": "complete", "model": "synthetic"})
        project["revision"] = 36
        project["history"]["past"] = [copy.deepcopy(project["edits"]) for _ in range(19)]
        return project

    def test_reviewed_cycle_protocol_really_reaches_history_cap_and_keeps_redo(self):
        project = self.fixture()
        baseline = copy.deepcopy(project)
        count, maximum = 0, 19

        def edit(action, **fields):
            nonlocal project, count, maximum
            project = domain.apply_edit(project, {"action": action, "revision": project["revision"], **fields})
            count += 1
            maximum = max(maximum, len(project["history"]["past"]))
            self.assertLessEqual(len(project["history"]["past"]), 200)
            self.assertEqual(project["words"], baseline["words"])
            return copy.deepcopy(project["edits"])

        for index in range(1, 65):
            word = (index - 1) % 8
            cut = edit("cut", word_ids=[word]); edit("undo")
            self.assertEqual(edit("redo"), cut); edit("undo")
            edit("correct", word_ids=[word], text=f"café 漢字 👩🏽‍💻 {index}"); edit("undo")
            for suffix in ("A", "B"):
                edit("rename_speaker", speaker="s2", name=f"Soak {index} {suffix}")
                edit("rename_speaker", speaker="s2", name=baseline["edits"]["speakers"]["s2"])
            cue = domain.caption_cues(project)[0]
            caption = edit("caption", cue_id=cue["id"], text=f"café 漢字 👩🏽‍💻 {index}")
            edit("undo")
            before = copy.deepcopy(project)
            project = json.loads(json.dumps(project, ensure_ascii=False))
            self.assertEqual(project, before, "Persisted JSON roundtrip changed state")
            self.assertEqual(edit("redo"), caption); edit("undo")
            if index == 32:
                self.assertEqual(edit("redo"), caption); edit("undo")
            self.assertEqual(project["edits"], baseline["edits"])
            self.assertEqual(project["history"]["future"], [caption])
        self.assertEqual((count, maximum, len(project["history"]["past"])), (898, 200, 199))
        self.assertEqual(project["revision"], 934)

    def test_plan_is_read_only_and_unpinned_source_cannot_be_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "not-created"
            args = SimpleNamespace(portable=Path(directory)/"input.mhte", source_ref=None,
                                   evidence=target, model_pack=Path(directory)/"model")
            with patch.object(soak, "inspect_portable", return_value=({"bytes": 100, "past": 19}, {})), \
                 patch.object(soak, "runtime_files", return_value=("abc", [{"working_copy_matches": True}])), \
                 patch.object(soak, "sha", return_value="script-sha"), patch.object(soak, "port_free", return_value=True), \
                 patch.object(soak.subprocess, "Popen") as process:
                result = soak.plan(args)
            self.assertFalse(result["runtime_pin_ready"])
            self.assertEqual(result["planned_soak_project_mutations"], 898)
            self.assertFalse(target.exists())
            process.assert_not_called()

    def test_cleanup_cannot_pass_with_live_browser_missing_profile_or_server(self):
        good = {"browser_closed": True, "remaining_browser_processes": [],
                "profile_removed": True, "server_stopped": True}
        self.assertTrue(soak.cleanup_passed(good, True, True))
        for field, bad in (("browser_closed", False), ("remaining_browser_processes", [{"pid": 123}]),
                           ("profile_removed", False), ("server_stopped", False), ("server_error", "changed PID")):
            with self.subTest(field=field):
                self.assertFalse(soak.cleanup_passed({**good, field: bad}, True, True))

    def test_changed_server_identity_cannot_be_signalled(self):
        instance = soak.Soak(SimpleNamespace(evidence=Path("/tmp/unused-soak-harness")), {})
        instance.server = Mock(); instance.server.poll.return_value = None
        instance.server_identity = {"pid": 999999, "uid": 1000, "start_ticks": "old"}
        instance.no_jobs = Mock()
        with patch.object(soak, "same_process", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "changed server identity"):
                instance.stop_server()
        instance.server.send_signal.assert_not_called()

    def test_active_owned_job_cannot_be_interrupted_by_restart(self):
        instance = soak.Soak(SimpleNamespace(evidence=Path("/tmp/unused-soak-harness")), {})
        instance.server = Mock(); instance.server.poll.return_value = None
        instance.server_identity = {"pid": 999999}
        instance.no_jobs = Mock(side_effect=RuntimeError("active job"))
        with patch.object(soak, "same_process", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "active job"):
                instance.stop_server()
        instance.server.send_signal.assert_not_called()

    def test_only_verified_idle_owned_server_receives_sigterm(self):
        instance = soak.Soak(SimpleNamespace(evidence=Path("/tmp/unused-soak-harness")), {})
        instance.server = Mock(); instance.server.poll.return_value = None
        instance.server_identity = {"pid": 999999}
        instance.no_jobs = Mock()
        with patch.object(soak, "same_process", side_effect=[True, False]):
            instance.stop_server()
        instance.no_jobs.assert_called_once()
        instance.server.send_signal.assert_called_once_with(soak.signal.SIGTERM)
        instance.server.wait.assert_called_once_with(timeout=40)

    def test_unpinned_runtime_cannot_start_even_after_clock_boundary(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/"not-created"
            instance = soak.Soak(SimpleNamespace(evidence=target, source_ref=None), {"runtime_pin_ready": False})
            with patch.object(soak, "NOT_BEFORE", datetime(2000, 1, 1, tzinfo=timezone.utc)), \
                 patch.object(soak.subprocess, "Popen") as process:
                with self.assertRaisesRegex(RuntimeError, "explicit committed runtime pin"):
                    instance.run()
            self.assertFalse(target.exists())
            process.assert_not_called()

    def test_pre_boundary_run_does_not_start_or_create_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)/"not-created"
            instance = soak.Soak(SimpleNamespace(evidence=target, source_ref="explicit"), {"runtime_pin_ready": True})
            with patch.object(soak, "NOT_BEFORE", datetime(2099, 1, 1, tzinfo=timezone.utc)), \
                 patch.object(soak.subprocess, "Popen") as process:
                with self.assertRaisesRegex(RuntimeError, "start boundary"):
                    instance.run()
            self.assertFalse(target.exists())
            process.assert_not_called()

    def test_midpoint_retention_does_not_make_removed_word_start_a_valid_seek_oracle(self):
        word = {"cut": False,"corrected": False,"text":"to","correction_group_ids":[83],"start":11.50,"end":11.70}
        ranges = [{"source_start":11.52,"source_end":121.68}]
        self.assertFalse(soak.eligible_word(word,ranges))
        with self.assertRaisesRegex(RuntimeError,"wholly inside"):
            soak.word_seek_target(word,ranges)
        word.update(start=38.26,end=38.42)
        self.assertEqual(soak.word_seek_target(word,ranges),38.26)
        word.update(start=121.0,end=121.2)
        self.assertFalse(soak.eligible_word(word,ranges),"Brief playback needs room before a join")

    def test_new_clock_is_explicit_utc_and_cannot_precede_phase4(self):
        for value in ("2026-12-02T14:00:00", "2026-12-02T15:00:00+01:00", "2026-12-02T11:00:00Z"):
            with self.subTest(value=value), self.assertRaises(RuntimeError):
                soak.run_boundary(SimpleNamespace(not_before_utc=value))
        self.assertEqual(soak.run_boundary(SimpleNamespace(not_before_utc="2026-12-02T15:00:00Z")),
                         datetime(2026,12,2,15,tzinfo=timezone.utc))

    @unittest.skipUnless(shutil.which("node"),"Node is required for the isolated viewport check")
    def test_partial_viewport_target_is_rejected_then_centered_and_hit_tested(self):
        harness = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
let rect={x:558.203125,y:997.578125,width:20.6875,height:35.25,right:578.890625,bottom:1032.828125},overlay=false,frames=0,scrolls=0;
const target={id:'word83',className:'word',getBoundingClientRect:()=>rect,contains:n=>n===target,
 scrollIntoView:options=>{assert.deepEqual(JSON.parse(JSON.stringify(options)),{block:'center',inline:'nearest'});scrolls++;rect={...rect,y:569.578125,bottom:604.828125};}};
const context=vm.createContext({innerWidth:1440,innerHeight:1000,
 document:{querySelector:()=>target,elementFromPoint:(x,y)=>y<0||y>=1000?null:overlay?{nodeName:'OVERLAY'}:target},
 requestAnimationFrame:fn=>{frames++;fn();}});
assert.equal(vm.runInContext(process.argv[1],context).ready,false,'Partially visible center outside viewport must fail');
(async()=>{await vm.runInContext(process.argv[2],context);assert.equal(scrolls,1);assert.equal(frames,2);
 assert.equal(vm.runInContext(process.argv[1],context).ready,true);overlay=true;
 assert.equal(vm.runInContext(process.argv[1],context).ready,false,'Covered center must fail');
 console.log('partial target rejected;2rAF centered target accepted; overlay rejected');})().catch(e=>{console.error(e);process.exitCode=1;});
'''
        result=subprocess.run([shutil.which("node"),"-e",harness,soak.click_geometry_script('[data-word-id="83"]'),
                               soak.click_setup_script('[data-word-id="83"]')],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)


if __name__ == "__main__":
    unittest.main()
