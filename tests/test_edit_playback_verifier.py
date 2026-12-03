"""Verifier logic for a removed prefix and a cut shorter than its sample timer.

The JavaScript recorder runs in an isolated Node context. These are harness
regressions, not evidence that a browser played the amended interview.
"""

import json
import shutil
import subprocess
import unittest

from scripts import verify_edit_playback as verifier


AMENDED_RANGES = [
    {"source_start": 4.84, "source_end": 11.48, "edit_start": 0.0, "edit_end": 6.64},
    {"source_start": 11.52, "source_end": 121.68, "edit_start": 6.64, "edit_end": 116.8},
    {"source_start": 600.0, "source_end": 689.2, "edit_start": 116.8, "edit_end": 206.0},
    {"source_start": 1199.4, "source_end": 1294.0, "edit_start": 206.0, "edit_end": 300.6},
]


def seek_events(target, seek_id=1, start_ms=100, completion_advance=0.006):
    common = {"seekId": seek_id, "seekTargetSource": target,
              "nativeEventTrusted": True, "eventTargetIsPlayer": True}
    return [{**common, "type": "seeking", "source": target, "ms": start_ms},
            {**common, "type": "seeked", "source": target + completion_advance, "ms": start_ms + 50}]


class EditPlaybackVerifierTests(unittest.TestCase):
    def test_removed_prefix_initial_edit_position_and_full_source_zero(self):
        self.assertEqual(verifier.initial_source_position("edit", AMENDED_RANGES), 4.84)
        self.assertEqual(verifier.initial_source_position("source", AMENDED_RANGES), 0.0)
        self.assertAlmostEqual(sum(r["source_end"] - r["source_start"] for r in AMENDED_RANGES), 300.6)

    def test_tiny_join_is_proved_by_native_target_without_any_large_sample_jump(self):
        observed = verifier.expected_join_observations(AMENDED_RANGES[:2], seek_events(11.52))
        self.assertAlmostEqual(observed[0]["cut_gap_seconds"], 0.04)
        self.assertAlmostEqual(observed[0]["native_target_tolerance_seconds"], 0.01)
        self.assertEqual(len(observed[0]["observed"]), 1)
        self.assertEqual(observed[0]["observed"][0]["duration_ms"], 50)

    def test_previous_edge_and_uncompleted_seek_cannot_pass_the_40ms_join(self):
        for events in (seek_events(11.48), seek_events(11.52)[:1], seek_events(11.52)[1:], []):
            with self.subTest(events=events):
                self.assertFalse(verifier.expected_join_observations(AMENDED_RANGES[:2], events)[0]["observed"])

    def test_completed_native_seek_may_advance_while_its_original_target_stays_exact(self):
        events = seek_events(11.52, completion_advance=0.04)
        self.assertTrue(verifier.expected_join_observations(AMENDED_RANGES[:2], events)[0]["observed"])
        events = seek_events(11.52, completion_advance=0.5)
        self.assertFalse(verifier.expected_join_observations(AMENDED_RANGES[:2], events)[0]["observed"])

    def test_synthetic_wrong_target_and_wrong_player_events_are_rejected(self):
        for field, value in (("nativeEventTrusted", False), ("eventTargetIsPlayer", False),
                             ("seekTargetSource", 11.48)):
            events = seek_events(11.52)
            events[0][field] = value
            with self.subTest(field=field):
                self.assertFalse(verifier.expected_join_observations(AMENDED_RANGES[:2], events)[0]["observed"])

    def test_seek_pair_requires_same_id_and_monotonic_event_order(self):
        for change in (lambda e: e[1].update(seekId=2), lambda e: e[1].update(ms=99)):
            events = seek_events(11.52)
            change(events)
            self.assertEqual(verifier.native_seek_pairs(events), [])

    def test_all_three_amended_joins_need_their_own_completed_seek(self):
        events = []
        for index, target in enumerate((11.52, 600.0, 1199.4), 1):
            events.extend(seek_events(target, seek_id=index, start_ms=index * 1000))
        self.assertTrue(all(r["observed"] for r in verifier.expected_join_observations(AMENDED_RANGES, events)))
        self.assertFalse(all(r["observed"] for r in verifier.expected_join_observations(AMENDED_RANGES, events[:-2])))
        self.assertEqual(verifier.expected_join_observations([{"source_start": 0, "source_end": 1800}], []), [])

    @unittest.skipUnless(shutil.which("node"), "Node is required for the isolated recorder check")
    def test_actual_javascript_records_native_pair_target_before_completion_advances(self):
        harness = r"""
const vm=require('node:vm'),assert=require('node:assert/strict');
const callbacks=new Map();let clock=0;
const player={currentTime:4.84,paused:true,seeking:false,readyState:4,playbackRate:1,
 addEventListener:(type,fn)=>callbacks.set(type,fn),removeEventListener:(type,fn)=>callbacks.delete(type)};
const context=vm.createContext({window:{},document:{getElementById:id=>id==='player'?player:{textContent:'0:00'}},
 performance:{now:()=>clock},Date,setInterval:()=>1,clearInterval(){},addEventListener(){},removeEventListener(){}});
const initial=vm.runInContext(process.argv[1],context);assert.equal(initial.edited,0);assert.equal(initial.source,4.84);
clock=6640;player.currentTime=11.52;player.seeking=true;callbacks.get('seeking')({isTrusted:true,target:player});
clock=6690;player.currentTime=11.526;player.seeking=false;callbacks.get('seeked')({isTrusted:true,target:player});
const result=context.window.__nativeEditProof.finish();assert.equal(callbacks.size,0);
assert.equal(result.nativeSeekEvents.length,2);assert.equal(result.nativeSeekEvents[0].source,11.52);
assert.equal(result.nativeSeekEvents[1].source,11.526);assert.equal(result.nativeSeekEvents[1].seekTargetSource,11.52);
assert.equal(result.nativeSeekEvents[0].seekId,result.nativeSeekEvents[1].seekId);
console.log(JSON.stringify(result.nativeSeekEvents));
"""
        result = subprocess.run([shutil.which("node"), "-e", harness, verifier.build_instrumentation(AMENDED_RANGES)],
                                text=True, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        observed = verifier.expected_join_observations(AMENDED_RANGES[:2], json.loads(result.stdout))
        self.assertEqual(len(observed[0]["observed"]), 1)


if __name__ == "__main__":
    unittest.main()
