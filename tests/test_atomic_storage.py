"""Real filesystem durability invariants for transcript state serialization."""
import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

from magic_transcript_editor import domain


storage = domain
if candidate := os.environ.get('MTE_ATOMIC_CANDIDATE'):
    spec = importlib.util.spec_from_file_location('mte_atomic_candidate', candidate)
    storage = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(storage)


class AtomicStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='mte-atomic-durability-')
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory/'project.json'
        self.original = b'{"previous":"valid saved state"}\n'
        self.path.write_bytes(self.original)

    def assert_original_and_no_partial(self):
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.directory.glob('*.partial')), [])

    def test_unicode_and_nested_state_round_trip(self):
        value = {'text':'雪 café 👩🏽‍💻', 'cuts':[{'start':1.25, 'end':2}],
                 'history':{'past':[{'caption':'two\nlines'}], 'future':[]}, 'empty':None, 'flag':False}
        storage.atomic_json(self.path, value)
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), value)
        self.assertEqual(list(self.directory.glob('*.partial')), [])

    def test_nonfinite_data_cannot_replace_saved_state(self):
        for number in (float('nan'), float('inf'), -float('inf')):
            with self.subTest(number=number), self.assertRaises(ValueError):
                storage.atomic_json(self.path, {'invalid':number})
            self.assert_original_and_no_partial()

    def test_unserializable_value_cannot_replace_saved_state(self):
        with self.assertRaises(TypeError):
            storage.atomic_json(self.path, {'invalid':object()})
        self.assert_original_and_no_partial()

    def test_invalid_unicode_cannot_replace_saved_state(self):
        with self.assertRaises(UnicodeEncodeError):
            storage.atomic_json(self.path, {'invalid':'\ud800'})
        self.assert_original_and_no_partial()

    def test_file_sync_interruption_keeps_previous_complete_state(self):
        with mock.patch.object(storage.os, 'fsync', side_effect=OSError('injected file sync interruption')):
            with self.assertRaises(OSError):
                storage.atomic_json(self.path, {'next':'complete data'})
        self.assert_original_and_no_partial()

    def test_rename_interruption_keeps_previous_complete_state(self):
        with mock.patch.object(storage.os, 'replace', side_effect=OSError('injected rename interruption')):
            with self.assertRaises(OSError):
                storage.atomic_json(self.path, {'next':'complete data'})
        self.assert_original_and_no_partial()

    def test_directory_sync_failure_leaves_complete_new_file(self):
        actual_sync = storage.os.fsync
        def fail_directory(descriptor):
            if stat.S_ISDIR(os.fstat(descriptor).st_mode):
                raise OSError('injected directory sync interruption')
            return actual_sync(descriptor)
        with mock.patch.object(storage.os, 'fsync', side_effect=fail_directory):
            with self.assertRaises(OSError):
                storage.atomic_json(self.path, {'next':'complete data'})
        self.assertEqual(json.loads(self.path.read_text()), {'next':'complete data'})
        self.assertEqual(list(self.directory.glob('*.partial')), [])

    def test_file_sync_precedes_replace_and_directory_sync_follows(self):
        actual_sync, actual_replace = storage.os.fsync, storage.os.replace
        operations = []
        def sync(descriptor):
            operations.append('directory_sync' if stat.S_ISDIR(os.fstat(descriptor).st_mode) else 'file_sync')
            return actual_sync(descriptor)
        def replace(source, destination):
            self.assertEqual(json.loads(Path(source).read_text()), {'next':'complete data'})
            self.assertEqual(Path(destination).read_bytes(), self.original)
            operations.append('replace')
            return actual_replace(source, destination)
        with mock.patch.object(storage.os,'fsync',side_effect=sync), mock.patch.object(storage.os,'replace',side_effect=replace):
            storage.atomic_json(self.path, {'next':'complete data'})
        self.assertEqual(operations, ['file_sync','replace','directory_sync'])


if __name__=='__main__':unittest.main()
