"""Safe offline-cleanup guards; all process enumeration/signals are stubbed."""
import importlib.util
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('offline_install_review_target',ROOT/'scripts/verify_offline_install.py')
verifier=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(verifier)
sys.path.insert(0,str(ROOT/'scripts'))
import verify_model_pack as pack_verifier
from magic_transcript_editor.transcription import RuntimePack


class OfflineNamespaceGuardTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='mte-offline-review-unit-')
        self.addCleanup(self.temporary.cleanup)
        self.root=Path(self.temporary.name)
        self.uid=os.getuid()
        self.host=os.readlink('/proc/self/ns/net')
        self.namespace='net:[9999999999]'
        self.config={'run_dir':str(self.root),'mode':'smoke','capacity':{},'port':18765,
                     'host_namespace':self.host,'uid':self.uid,'run_id':'a'*32}
        self.proof={'run_dir':str(self.root),'host_namespace':self.host,'namespace':self.namespace,
                    'run_id':'a'*32,'drop_to_uid':self.uid,'loopback_setup_only':True}

    def test_host_namespace_worker_rejection_never_requests_cleanup(self):
        with patch.object(verifier,'cleanup_namespace') as cleanup,patch.object(verifier,'namespace_processes') as processes:
            with self.assertRaisesRegex(ValueError,'host namespace'):
                verifier.worker(self.config)
        cleanup.assert_not_called();processes.assert_not_called()

    def test_host_cleanup_rejected_before_process_enumeration(self):
        with patch.object(verifier,'namespace_processes') as processes,patch.object(verifier.signal,'pidfd_send_signal') as send:
            with self.assertRaisesRegex(ValueError,'host namespace'):
                verifier.cleanup_namespace(self.host,self.uid,config=self.config)
        processes.assert_not_called();send.assert_not_called()

    def test_wrong_uid_worker_rejection_never_requests_cleanup(self):
        config={**self.config,'host_namespace':self.namespace,'uid':self.uid+1}
        with patch.object(verifier,'cleanup_namespace') as cleanup:
            with self.assertRaisesRegex(ValueError,'expected ordinary UID'):
                verifier.worker(config)
        cleanup.assert_not_called()

    def test_ordinary_owned_receipt_cannot_authorize_signals(self):
        verifier.atomic_json(self.root/'namespace-bootstrap.json',self.proof)
        with patch.object(verifier,'namespace_processes') as processes:
            with self.assertRaisesRegex(ValueError,'root-written'):
                verifier.cleanup_namespace(self.namespace,self.uid,config=self.config)
        processes.assert_not_called()

    def test_receipt_symlink_is_rejected_without_enumeration(self):
        verifier.atomic_json(self.root/'elsewhere.json',self.proof)
        (self.root/'namespace-bootstrap.json').symlink_to(self.root/'elsewhere.json')
        with patch.object(verifier,'namespace_processes') as processes:
            with self.assertRaises(OSError):
                verifier.cleanup_namespace(self.namespace,self.uid,config=self.config)
        processes.assert_not_called()

    def test_root_receipt_must_match_run_namespace_uid_and_directory(self):
        variants=[{'run_id':'b'*32},{'namespace':'net:[8888888888]'}, {'host_namespace':'net:[7777777777]'},
                  {'drop_to_uid':self.uid+1},{'run_dir':str(self.root/'other')},{'loopback_setup_only':False}]
        for variant in variants:
            with self.subTest(variant=variant):
                verifier.atomic_json(self.root/'namespace-bootstrap.json',{**self.proof,**variant})
                info=SimpleNamespace(st_mode=stat.S_IFREG|0o644,st_uid=0,st_size=4096)
                with patch.object(verifier.os,'fstat',return_value=info),patch.object(verifier,'namespace_processes') as processes:
                    with self.assertRaisesRegex(ValueError,'does not match this run'):
                        verifier.cleanup_namespace(self.namespace,self.uid,config=self.config)
                processes.assert_not_called()

    def test_known_owned_cleanup_rechecks_process_identity_and_uses_pidfd(self):
        identity={'pid':99999999,'uid':self.uid,'network_namespace':self.namespace,'start_ticks':'1234','state':'S','command':'synthetic owned process'}
        with patch.object(verifier,'namespace_ownership',return_value=self.proof), \
             patch.object(verifier,'namespace_processes',side_effect=[[identity],[]]), \
             patch.object(verifier,'proc_identity',return_value=identity), \
             patch.object(verifier.os,'pidfd_open',return_value=12345) as opened, \
             patch.object(verifier.signal,'pidfd_send_signal') as send, \
             patch.object(verifier.os,'close') as closed:
            result=verifier.cleanup_namespace(self.namespace,self.uid,config=self.config)
        opened.assert_called_once_with(identity['pid'],0)
        send.assert_called_once_with(12345,signal.SIGTERM)
        closed.assert_called_once_with(12345)
        self.assertEqual(result['remaining_live_processes'],[])
        self.assertEqual(result['ownership_run_id'],self.proof['run_id'])

    def test_pid_reuse_after_open_does_not_signal_replacement(self):
        identity={'pid':99999999,'uid':self.uid,'network_namespace':self.namespace,'start_ticks':'1234','state':'S','command':'synthetic owned process'}
        reused={**identity,'start_ticks':'changed'}
        with patch.object(verifier,'namespace_ownership',return_value=self.proof), \
             patch.object(verifier,'namespace_processes',side_effect=[[identity],[]]), \
             patch.object(verifier,'proc_identity',side_effect=[identity,reused]), \
             patch.object(verifier.os,'pidfd_open',return_value=12345), \
             patch.object(verifier.signal,'pidfd_send_signal') as send,patch.object(verifier.os,'close'):
            verifier.cleanup_namespace(self.namespace,self.uid,config=self.config)
        send.assert_not_called()

    def test_owned_namespace_still_cleans_after_a_later_preflight_failure(self):
        with patch.object(verifier,'namespace_ownership',return_value=self.proof), \
             patch.object(verifier,'network_proof',side_effect=ValueError('synthetic later network check failure')), \
             patch.object(verifier,'cleanup_namespace',return_value={'signals':[],'remaining_live_processes':[]}) as cleanup:
            with self.assertRaisesRegex(ValueError,'later network check failure'):
                verifier.worker(self.config)
        cleanup.assert_called_once_with(self.host,self.uid,excluded={os.getpid()},config=self.config)


@unittest.skipUnless((ROOT/'model-pack/manifest.json').is_file(), 'The real pinned local pack is needed for binding checks')
class OfflinePackBindingTests(unittest.TestCase):
    def setUp(self):
        self.source=ROOT/'model-pack'
        self.original=json.loads((self.source/'manifest.json').read_text())
        self.original_sha=hashlib.sha256((self.source/'manifest.json').read_bytes()).hexdigest()
        self.temporary=tempfile.TemporaryDirectory(prefix='mte-pack-binding-unit-')
        self.addCleanup(self.temporary.cleanup)
        self.pack=Path(self.temporary.name)
        # These bytes remain read-only. Only the independent manifest changes.
        for item in self.original['files']:
            target=self.pack/item['path'];target.parent.mkdir(parents=True,exist_ok=True)
            os.link(self.source/item['path'],target)

    def tearDown(self):
        self.assertEqual(hashlib.sha256((self.source/'manifest.json').read_bytes()).hexdigest(),self.original_sha)

    def manifest(self,value):
        (self.pack/'manifest.json').write_text(json.dumps(value)+'\n')

    def test_pinned_model_and_runtime_paths_must_match_actual_application(self):
        for role in ('model','runtime'):
            with self.subTest(role=role):
                manifest=copy.deepcopy(self.original)
                manifest[role]['path']='licenses/openai-whisper-MIT.txt'
                self.manifest(manifest)
                with self.assertRaisesRegex(ValueError,'paths.*roles'):
                    pack_verifier.verify(self.pack)
                self.assertFalse(RuntimePack(self.pack).status()['ready'])

    def test_required_runtime_model_and_notice_roles_are_bound(self):
        required=('whisper-cli','ggml-small.en-q5_1.bin','licenses/whisper.cpp-MIT.txt',
                  'licenses/openai-whisper-MIT.txt','licenses/GCC-runtime-copyright.txt',
                  'licenses/GPL-3.0.txt','licenses/GCC-Runtime-Library-Exception-3.1.txt','model-sources.json')
        for path in required:
            with self.subTest(path=path):
                manifest=copy.deepcopy(self.original)
                next(x for x in manifest['files'] if x['path']==path)['role']='incorrect-role'
                self.manifest(manifest)
                with self.assertRaisesRegex(ValueError,'redistribution notice'):
                    pack_verifier.verify(self.pack)
                self.assertFalse(RuntimePack(self.pack).status()['ready'])

    def test_unchanged_real_pack_remains_accepted_without_inference(self):
        self.manifest(self.original)
        result=pack_verifier.verify(self.pack)
        self.assertEqual(result['file_integrity'],'passed')
        self.assertEqual(result['runtime_help'],'passed')
        self.assertEqual(result['inference_smoke'],'not-requested')
        self.assertTrue(RuntimePack(self.pack).status()['ready'])


if __name__=='__main__':unittest.main()
