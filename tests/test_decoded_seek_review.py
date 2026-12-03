"""Independent decode-queue review using real app handlers and domain edits."""
import json
from pathlib import Path
import subprocess
import unittest

from magic_transcript_editor import domain
from tests import test_immediate_preview as immediate

ROOT = Path(__file__).resolve().parents[1]
HARNESS = immediate.HARNESS.replace("vm.createContext({assert,Element", "vm.createContext({console,assert,Element")
PLAY_CONTROL = r"""
const playRequests=[];
player.videoWidth=160;
player.play=function(){
  this.paused=false; this.emit('play');
  return new Promise((resolve,reject)=>playRequests.push({resolve,reject}));
};
const settlePlay=async()=>{for(const request of playRequests.splice(0))request.resolve();await Promise.resolve();};
const failPlay=async(name='NotSupportedError')=>{
  const error=new Error('Controlled decoder failure');error.name=name;
  for(const request of playRequests.splice(0))request.reject(error);
  await Promise.resolve();
};
const repaired=project=>({...project,playback:{status:'ready',sha256:'b'.repeat(64)}});
"""


@unittest.skipUnless(immediate.NODE, "Node required for isolated actual-handler checks")
class DecodedSeekReviewTests(unittest.TestCase):
    def setUp(self):
        fixture=immediate.ImmediatePreviewTests()
        fixture.setUp()
        self.fixtures=fixture.fixtures
        saved=domain.new_project("one-frame","A retained source frame",{
            "name":"generated.mov","file":"source.mov","duration":1.001,
            "fps":"60000/1001","has_video":True})
        saved=domain.set_transcript(saved,[{"text":"first","start":.1,"end":.2},
                                           {"text":"second","start":.4,"end":.5}],{"model":"synthetic"})
        for ids in ([0],[1]):
            saved=domain.apply_edit(saved,{"action":"cut","word_ids":ids,"revision":saved["revision"]})
        first,second=saved["edits"]["cuts"]
        saved=domain.apply_edit(saved,{"action":"cut_boundary","cut_id":second["id"],
                                      "start":first["end"]+1001/60000,"end":1.001,"revision":saved["revision"]})
        self.fixtures["single"]=domain.view_project(saved)

    def run_js(self,code):
        result=subprocess.run([immediate.NODE,"-e",HARNESS,str(ROOT/"magic_transcript_editor/static/app.js"),
                               PLAY_CONTROL+code,json.dumps(self.fixtures)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)

    def test_repair_switch_preserves_latest_pending_explicit_word(self):
        self.run_js("""
          setProject(fixtures.prefix); chooseWord(2); chooseWord(3);
          player.emit('error'); assert.equal(state.playbackError,true);
          setProject(repaired(fixtures.prefix)); noEarlySeek();
          close(state.pendingSeek.position,6.3); decode();close(player.currentTime,6.3);
          assert.equal(state.playbackError,false);noEarlySeek();
        """)

    def test_queued_play_allows_latest_word_seek_to_win_once_decoded(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(2);const starting=playMedia();
          chooseWord(3);metadata();noEarlySeek();decode();await settlePlay();await starting;
          close(player.currentTime,6.3);assert.equal(player.paused,false);noEarlySeek();
          const writes=player.seekWrites.length;
          for(let i=0;i<20;i++){decode();player.emit('loadedmetadata');updatePlayback();}
          assert.equal(player.seekWrites.length,writes,'Stable playback must not repeatedly restart the seek');
        """)

    def test_play_then_source_audition_during_decode_keeps_explicit_cut_word(self):
        self.run_js("""
          setProject(fixtures.prefix);const starting=playMedia();chooseWord(0);
          metadata();noEarlySeek();decode();await settlePlay();await starting;
          close(player.currentTime,.2);assert.equal(state.mode,'source');assert.equal(player.paused,false);
        """)

    def test_source_play_then_edit_toggle_reconciles_queued_cut_position(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(0);const starting=playMedia();
          click('mode-edit');metadata();noEarlySeek();decode();await settlePlay();await starting;
          close(player.currentTime,firstRetained);assert.equal(state.mode,'edit');noEarlySeek();
        """)

    def test_failed_play_then_repair_retains_pending_target_and_can_retry(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(3);const starting=playMedia();
          await failPlay();await starting;player.emit('error');
          close(state.pendingSeek.position,6.3);assert.equal(state.playbackError,true);noEarlySeek();
          setProject(repaired(fixtures.prefix));metadata();noEarlySeek();decode();
          close(player.currentTime,6.3);assert.equal(player.paused,true);assert.equal(state.playbackError,false);
          const retry=playMedia();await settlePlay();await retry;close(player.currentTime,6.3);
        """)

    def test_different_project_discards_previous_pending_word_position(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(3);
          setProject({...fixtures.prefix,id:'different'});metadata();noEarlySeek();decode();
          close(player.currentTime,firstRetained);assert.equal(state.pendingSeek,null);noEarlySeek();
        """)

    def test_repair_of_previously_decoded_media_preserves_current_source_position(self):
        self.run_js("""
          openDecodedProject(fixtures.prefix);seekSource(6.3);player.emit('error');
          setProject(repaired(fixtures.prefix));assert.equal(state.mediaDecoded,false);
          const count=player.seekWrites.length;metadata();assert.equal(player.seekWrites.length,count);
          decode();close(player.currentTime,6.3);assert.equal(player.seekWrites.length,count+1);
          decode();assert.equal(player.seekWrites.length,count+1);
        """)

    def test_intentional_pause_during_pending_play_does_not_notify_failure(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(3);$('notice').hidden=true;
          const starting=playMedia();player.pause();await failPlay('AbortError');await starting;
          assert.equal($('notice').hidden,true);close(state.pendingSeek.position,6.3);
        """)

    def test_old_play_rejection_during_source_repair_does_not_taint_new_play(self):
        self.run_js("""
          setProject(fixtures.prefix);chooseWord(3);$('notice').hidden=true;
          const oldPlay=playMedia();setProject(repaired(fixtures.prefix));const newPlay=playMedia();
          const error=new Error('Old source decoder failed');error.name='NotSupportedError';
          playRequests.shift().reject(error);await oldPlay;
          assert.equal($('notice').hidden,true);noEarlySeek();decode();
          await settlePlay();await newPlay;close(player.currentTime,6.3);assert.equal(player.paused,false);
        """)

    def test_current_source_decoder_failure_still_notifies(self):
        self.run_js("""
          setProject(fixtures.prefix);$('notice').hidden=true;
          const starting=playMedia();await failPlay('NotSupportedError');await starting;
          assert.equal($('notice').hidden,false);
          assert.ok($('notice-text').textContent.includes('Playback could not start'));
          assert.ok($('notice-text').textContent.includes('Controlled decoder failure'));
        """)

    def test_abort_while_play_is_still_requested_is_not_silently_suppressed(self):
        self.run_js("""
          setProject(fixtures.prefix);$('notice').hidden=true;
          const starting=playMedia();assert.equal(player.paused,false);
          await failPlay('AbortError');await starting;
          assert.equal($('notice').hidden,false);
          assert.ok($('notice-text').textContent.includes('Playback could not start'));
        """)

    def test_valid_single_frame_at_fractional_rate_remains_playable(self):
        self.run_js("""
          openDecodedProject(fixtures.single);const start=fixtures.single.ranges[0].source_start;
          close(player.currentTime,start);close(nextRetained(start),start);
          const starting=playMedia();updatePlayback();assert.equal(player.paused,false);
          close(player.currentTime,start);await settlePlay();await starting;
        """)


if __name__ == '__main__':
    unittest.main()
