"""Semantic export checks against real generated media; no recognizer or server."""
import copy
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import wave
import xml.etree.ElementTree as ET

from magic_transcript_editor import domain, media

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('offline_outputs_target', ROOT/'scripts/verify_offline_install.py')
verifier = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(verifier)


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Actual FFmpeg/ffprobe required')
class ActualOfflineOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix='mte-offline-output-test-')
        cls.root = Path(cls.temporary.name)
        cls.project_dir = cls.root/'project'
        source = cls.project_dir/'media/source.mp4'
        source.parent.mkdir(parents=True)
        subprocess.run(['ffmpeg','-nostdin','-v','error','-filter_threads','2','-f','lavfi','-i',
                        'testsrc2=size=160x90:rate=25:duration=2.4','-f','lavfi','-i',
                        'sine=frequency=731:sample_rate=48000:duration=2.4','-c:v','libx264','-threads','2',
                        '-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-ac','2','-y',str(source)],
                       check=True,capture_output=True,timeout=30)
        metadata = media.probe_media(source)
        metadata['file'] = 'media/source.mp4'
        project = domain.new_project('synthetic-output', 'Generated output oracle', metadata)
        project = domain.set_transcript(project,[{'text':text,'start':start,'end':end}for text,start,end in
                    [('Alpha',.1,.5),('OMIT',.9,1.1),('Café',1.3,1.7),('end',1.9,2.1)]],
                    {'model':'synthetic test markers only; no recognition'})
        project = domain.apply_edit(project,{'revision':project['revision'],'action':'cut','word_ids':[1]})
        project = domain.apply_edit(project,{'revision':project['revision'],'action':'cut_boundary',
                                            'cut_id':project['edits']['cuts'][0]['id'],'start':.8,'end':1.2})
        cls.project = project
        cls.view = domain.view_project(project)
        cls.exports = cls.project_dir/'exports'
        cls.result = media.export_project(project,cls.project_dir,cls.exports)
        cls.original_source_sha = media.sha256_file(source)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory(prefix='mte-offline-output-mutant-')
        self.addCleanup(self.scratch.cleanup)
        self.directory = Path(self.scratch.name)/'exports'
        shutil.copytree(self.exports,self.directory)
        self.result = copy.deepcopy(self.__class__.result)
        self.receipt = {}

    def path(self,suffix):
        return next(self.directory/x['name']for x in self.result['files']if Path(x['name']).suffix==suffix)

    def refresh(self,path):
        # Self-consistent file hashes alone cannot prove the output matches the edit.
        entry = next(x for x in self.result['files']if x['name']==path.name)
        entry.update(bytes=path.stat().st_size,sha256=media.sha256_file(path))

    def validate(self):
        verifier.validate_outputs(self.result,self.view,self.directory,self.receipt)

    def mutate_mlt(self,callback):
        path = self.path('.mlt');tree=ET.parse(path);callback(tree);tree.write(path,encoding='utf-8',xml_declaration=True);self.refresh(path)

    def transcode_mp4(self,arguments):
        target = self.path('.mp4');output=target.with_name('mutated.mp4')
        subprocess.run(['ffmpeg','-nostdin','-v','error','-filter_threads','2','-i',str(target),
                        *arguments,'-threads','2','-y',str(output)],check=True,capture_output=True,timeout=30)
        output.replace(target);self.refresh(target)

    def test_real_export_has_exact_decoded_frames_pcm_and_edited_sidecars(self):
        self.validate();proof=self.receipt['export_validation']
        self.assertEqual(proof['decoded_video_frames'],50)
        self.assertEqual(proof['fps_fraction'],'25')
        self.assertEqual(proof['wav_samples'],96000)
        self.assertEqual(proof['mlt_source_frame_ranges'],[(0,19),(30,59)])
        self.assertTrue(proof['srt_matches_saved_caption_text_and_times'])
        self.assertEqual(media.sha256_file(self.project_dir/'media/source.mp4'),self.original_source_sha)

    def test_actual_cleared_caption_exports_no_empty_srt_cue(self):
        cue=self.view['caption_cues'][0]
        cleared=domain.apply_edit(self.project,{'revision':self.project['revision'],'action':'caption',
                     'cue_id':cue['id'],'text':'','start':cue['start'],'end':cue['end']})
        directory=Path(self.scratch.name)/'cleared-exports'
        result=media.export_project(cleared,self.project_dir,directory);receipt={}
        view=domain.view_project(cleared)
        self.assertTrue(any(not item['text'] for item in view['caption_cues']))
        verifier.validate_outputs(result,view,directory,receipt)
        self.assertEqual(receipt['export_validation']['srt_cues'],len(view['caption_cues'])-1)

    def test_actual_wav_extra_8ms_is_rejected_even_with_updated_file_hash(self):
        path=self.path('.wav')
        with wave.open(str(path),'rb')as src:params=src.getparams();payload=src.readframes(src.getnframes())
        with wave.open(str(path),'wb')as dst:dst.setparams(params);dst.writeframes(payload+b'\0'*(384*4))
        self.refresh(path)
        with self.assertRaisesRegex(ValueError,'WAV sample count'):self.validate()

    def test_truncated_pcm_payload_cannot_pass_a_declared_full_frame_count(self):
        path=self.path('.wav');path.write_bytes(path.read_bytes()[:-400]);self.refresh(path)
        with self.assertRaisesRegex(ValueError,'WAV sample count'):self.validate()

    def test_wrong_wav_sample_rate_is_rejected(self):
        path=self.path('.wav')
        with wave.open(str(path),'rb')as src:params=src.getparams();payload=src.readframes(src.getnframes())
        with wave.open(str(path),'wb')as dst:dst.setparams(params);dst.setframerate(44100);dst.writeframes(payload)
        self.refresh(path)
        with self.assertRaisesRegex(ValueError,'stereo 48 kHz'):self.validate()

    def test_same_count_and_times_but_wrong_caption_text_is_rejected(self):
        path=self.path('.srt');path.write_text(path.read_text().replace('Alpha','WRONG',1));self.refresh(path)
        with self.assertRaisesRegex(ValueError,'cue text differs'):self.validate()

    def test_valid_but_shifted_caption_timestamp_is_rejected(self):
        path=self.path('.srt');text=path.read_text();self.assertIn('00:00:00,500',text)
        path.write_text(text.replace('00:00:00,500','00:00:00,499',1));self.refresh(path)
        with self.assertRaisesRegex(ValueError,'cue times differ'):self.validate()

    def test_bad_srt_numbering_is_rejected(self):
        path=self.path('.srt');path.write_text('9'+path.read_text()[1:]);self.refresh(path)
        with self.assertRaisesRegex(ValueError,'numbering'):self.validate()

    def test_same_length_mlt_clip_shifted_by_one_source_frame_is_rejected(self):
        def shift(tree):
            entry=tree.find(".//playlist[@id='playlist0']/entry")
            entry.set('in',str(int(entry.get('in'))+1));entry.set('out',str(int(entry.get('out'))+1))
        self.mutate_mlt(shift)
        with self.assertRaisesRegex(ValueError,'source in/out'):self.validate()

    def test_mlt_source_must_have_frozen_bytes_not_just_exist(self):
        unrelated=self.directory/'unrelated.mp4';unrelated.write_bytes(b'different source')
        self.mutate_mlt(lambda tree:setattr(tree.find(".//chain[@id='source']/property[@name='resource']"),'text',str(unrelated)))
        with self.assertRaisesRegex(ValueError,'source bytes differ'):self.validate()

    def test_wrong_mlt_profile_rate_is_rejected(self):
        self.mutate_mlt(lambda tree:tree.find('profile').set('frame_rate_num','24'))
        with self.assertRaisesRegex(ValueError,'MLT frame rate'):self.validate()

    def test_wrong_mlt_total_duration_is_rejected(self):
        self.mutate_mlt(lambda tree:tree.find(".//tractor[@id='tractor']").set('out','48'))
        with self.assertRaisesRegex(ValueError,'timeline duration'):self.validate()

    def test_actual_missing_video_frame_fails_despite_correct_container_length(self):
        self.transcode_mp4(['-vf',r'select=not(eq(n\,10)),setpts=N/25/TB','-fps_mode','passthrough',
                            '-c:v','libx264','-c:a','copy'])
        with self.assertRaisesRegex(ValueError,'frame count'):self.validate()

    def test_actual_wrong_video_rate_fails_inside_old_container_tolerance(self):
        self.transcode_mp4(['-vf','setpts=50/49*PTS','-r','49/2','-c:v','libx264','-c:a','copy'])
        with self.assertRaisesRegex(ValueError,'frame rate'):self.validate()

    def test_actual_short_audio_stream_fails_with_full_video_duration(self):
        self.transcode_mp4(['-map','0:v:0','-map','0:a:0','-c:v','copy','-af','atrim=duration=1.9',
                            '-c:a','aac','-ar','48000'])
        with self.assertRaisesRegex(ValueError,'audio stream duration'):self.validate()

    def test_actual_nonzero_stream_start_is_rejected(self):
        self.transcode_mp4(['-map','0','-c','copy','-output_ts_offset','0.04'])
        with self.assertRaisesRegex(ValueError,'starts outside edited time zero'):self.validate()


@unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'), 'Actual FFmpeg/ffprobe required')
class ActualFractionalOfflineOutputTests(unittest.TestCase):
    def test_real_fractional_rate_export_passes_exact_frame_and_pcm_clocks(self):
        with tempfile.TemporaryDirectory(prefix='mte-offline-fractional-output-') as temporary:
            directory=Path(temporary);source=directory/'media/source.mp4';source.parent.mkdir()
            subprocess.run(['ffmpeg','-nostdin','-v','error','-filter_threads','2','-f','lavfi','-i',
                            'testsrc2=size=160x90:rate=30000/1001:duration=3.003','-f','lavfi','-i',
                            'sine=frequency=929:sample_rate=48000:duration=3.003','-c:v','libx264',
                            '-threads','2','-pix_fmt','yuv420p','-c:a','aac','-ar','48000','-ac','2',
                            '-video_track_timescale','30000','-y',str(source)],
                           check=True,capture_output=True,timeout=30)
            metadata=media.probe_media(source);metadata['file']='media/source.mp4'
            project=domain.new_project('synthetic-fractional','Generated fractional output oracle',metadata)
            result=media.export_project(project,directory,directory/'exports');receipt={}
            verifier.validate_outputs(result,domain.view_project(project),directory/'exports',receipt)
            proof=receipt['export_validation']
            self.assertEqual(proof['decoded_video_frames'],90)
            self.assertEqual(proof['fps_fraction'],'30000/1001')
            self.assertEqual(proof['wav_samples'],144144)
            self.assertEqual(proof['mlt_source_frame_ranges'],[(0,89)])


if __name__=='__main__':unittest.main()
