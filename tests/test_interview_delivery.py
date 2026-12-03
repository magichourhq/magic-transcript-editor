"""Portable delivery safeguards on tiny explicitly synthetic local fixtures."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location('interview_delivery_target',ROOT/'scripts/package_interview_delivery.py')
pack=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(pack)


class InterviewDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='mte-interview-delivery-test-')
        self.addCleanup(self.temporary.cleanup)
        self.directory=Path(self.temporary.name);self.bundle=self.directory/'bundle';self.bundle.mkdir()
        source=self.bundle/'media/source.mp4';source.parent.mkdir();source.write_bytes(b'Explicit synthetic bytes, not playable media or interview output.')
        self.source_sha=pack.digest(source)
        project={'id':'synthetic-test-only','revision':0,'media':{'file':'media/source.mp4','sha256':self.source_sha}}
        raw=json.dumps(project).encode();self.project_sha=hashlib.sha256(raw).hexdigest()
        with zipfile.ZipFile(self.bundle/'interview-r36.mhte','w')as z:
            z.writestr('project.json',raw);z.write(source,'media/source.mp4');z.writestr('checksums.json',json.dumps({'project.json':self.project_sha,'media/source.mp4':self.source_sha}))
        (self.bundle/'cut-r36.mlt').write_text('<mlt><chain id="source"><property name="resource">media/source.mp4</property></chain><playlist id="playlist0"><entry producer="source" in="0" out="24"/></playlist></mlt>')
        (self.bundle/'cut-r36-attribution.txt').write_text('Synthetic packaging fixture only; no real media license assertion.')
        self.roles={p.relative_to(self.bundle).as_posix():'synthetic-test-only'for p in self.bundle.rglob('*')if p.is_file()}
        self.manifest={'schema_version':1,'media_license':'CC-BY-3.0','application_license':'MIT','application_payload_included':False,
                       'model_pack_included':False,'source_sha256':self.source_sha,'native_project_json_sha256':self.project_sha,
                       'mlt_source_frame_ranges':[[0,24]],'files':pack.file_table(self.bundle,self.roles)}
        pack.seal(self.bundle,self.manifest)

    def reseal(self):
        self.manifest['files']=pack.file_table(self.bundle,self.roles);pack.seal(self.bundle,self.manifest)

    def verify(self):return pack.verify_directory(self.bundle,canonical=False)

    def test_tiny_fixture_verifies_file_native_checksums_and_relative_mlt(self):
        result=self.verify();self.assertEqual(result['native_project_checksums_verified'],2)
        self.assertEqual(result['mlt_source_frame_ranges'],[(0,24)])

    def test_generic_fixture_cannot_pass_as_canonical_interview(self):
        with self.assertRaisesRegex(ValueError,'canonical'):pack.verify_directory(self.bundle)

    def test_build_refuses_existing_output_before_reading_canonical_inputs(self):
        sentinel=self.bundle/'preserve.txt';sentinel.write_text('keep')
        with self.assertRaisesRegex(ValueError,'must not exist'):pack.build(self.bundle,repo=self.directory/'not-a-repository')
        self.assertEqual(sentinel.read_text(),'keep')

    def test_changed_payload_rejected_without_trusting_self_manifest(self):
        (self.bundle/'media/source.mp4').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'checksum mismatch'):self.verify()

    def test_unexpected_file_rejected(self):
        (self.bundle/'unlisted.txt').write_text('extra')
        with self.assertRaisesRegex(ValueError,'unexpected'):self.verify()

    def test_symlink_payload_rejected_even_when_bytes_match(self):
        source=self.bundle/'media/source.mp4';outside=self.directory/'outside.mp4';source.rename(outside);source.symlink_to(outside)
        with self.assertRaisesRegex(ValueError,'symlink'):self.verify()

    def test_manifest_path_escape_rejected_before_read(self):
        self.manifest['files'][0]['path']='../outside';None
        (self.bundle/'handoff-manifest.json').write_text(json.dumps(self.manifest))
        with self.assertRaises(ValueError):self.verify()

    def test_resealed_absolute_mlt_resource_still_rejected(self):
        path=self.bundle/'cut-r36.mlt';tree=ET.parse(path);tree.find('.//property').text=str(self.bundle/'media/source.mp4');tree.write(path);self.reseal()
        with self.assertRaisesRegex(ValueError,'bundle-relative'):self.verify()

    def test_resealed_absolute_mlt_root_still_rejected(self):
        path=self.bundle/'cut-r36.mlt';tree=ET.parse(path);tree.getroot().set('root',str(self.bundle));tree.write(path);self.reseal()
        with self.assertRaisesRegex(ValueError,'bundle-relative'):self.verify()

    def test_resealed_changed_edit_ranges_still_rejected(self):
        path=self.bundle/'cut-r36.mlt';tree=ET.parse(path);tree.find('.//entry').set('out','23');tree.write(path);self.reseal()
        with self.assertRaisesRegex(ValueError,'clips differ'):self.verify()

    def test_native_zip_wrong_member_hash_rejected(self):
        path=self.bundle/'interview-r36.mhte'
        with zipfile.ZipFile(path)as z:items={n:z.read(n)for n in z.namelist()}
        items['media/source.mp4']=b'not the original synthetic source'
        with zipfile.ZipFile(path,'w')as z:
            for name,value in items.items():z.writestr(name,value)
        self.reseal()
        with self.assertRaisesRegex(ValueError,'Native project checksum'):self.verify()

    def test_resealed_external_extra_resource_is_rejected(self):
        path=self.bundle/'cut-r36.mlt';tree=ET.parse(path)
        chain=ET.SubElement(tree.getroot(),'chain',{'id':'other'})
        ET.SubElement(chain,'property',{'name':'resource'}).text='/outside/not-part-of-bundle.mp4'
        tree.write(path);self.reseal()
        with self.assertRaisesRegex(ValueError,'external resource'):self.verify()

    def test_resealed_other_clip_producer_is_rejected(self):
        path=self.bundle/'cut-r36.mlt';tree=ET.parse(path);tree.find('.//entry').set('producer','other')
        tree.write(path);self.reseal()
        with self.assertRaisesRegex(ValueError,'different producer'):self.verify()

    def test_license_manifest_cannot_relabel_media_as_mit(self):
        self.manifest['media_license']='MIT';pack.seal(self.bundle,self.manifest)
        with self.assertRaisesRegex(ValueError,'license'):self.verify()

    def test_mlt_rewrite_preserves_original_and_all_other_semantics(self):
        original=self.directory/'canonical.mlt';original.write_text('<mlt root="/old/exports" custom="keep"><profile frame_rate_num="25"/><chain id="source"><property name="resource">/old/source.mp4</property><property name="other">keep</property></chain><playlist id="playlist0"><entry producer="source" in="121" out="286"/></playlist></mlt>')
        before=original.read_bytes();output=self.directory/'portable.mlt';proof=pack.rewrite_mlt(original,output)
        self.assertEqual(original.read_bytes(),before);self.assertEqual(proof['portable_resource'],'media/source.mp4')
        tree=ET.parse(output);self.assertEqual(tree.getroot().get('custom'),'keep');self.assertEqual(tree.find('.//entry').get('in'),'121')
        self.assertEqual(tree.find(".//property[@name='other']").text,'keep')

    def test_relative_bundle_survives_move_with_original_location_absent(self):
        old=self.bundle;new=self.directory/'relocated';before=self.verify();old.rename(new);self.bundle=new
        after=self.verify();self.assertFalse(old.exists());self.assertEqual(before['manifest_sha256'],after['manifest_sha256'])
        self.assertTrue(Path(after['source']).is_file())


class StrictCanonicalBindingTests(unittest.TestCase):
    """Tiny content-identity fixture; patched pins are not canonical media proof."""
    def setUp(self):
        InterviewDeliveryTests.setUp(self)
        for name in pack.REQUIRED_CANONICAL:
            target=self.bundle/name;target.parent.mkdir(parents=True,exist_ok=True)
            if not target.exists():target.write_bytes(('Explicit synthetic member '+name).encode())
        original=self.directory/'canonical.mlt'
        original.write_text('<mlt root="/original/exports"><chain id="source"><property name="resource">/original/source.mp4</property></chain><playlist id="playlist0">'+
             ''.join('<entry producer="source" in="%d" out="%d"/>'%(a,b)for a,b in [(121,286),(288,3041),(15000,17229),(29985,32349)])+'</playlist></mlt>')
        ET.parse(original).write(original,encoding='utf-8',xml_declaration=True)
        transformation=pack.rewrite_mlt(original,self.bundle/'cut-r36.mlt')
        entries=[]
        for name in sorted(pack.CANONICAL_EXPORT_NAMES):
            path=original if name=='cut-r36.mlt'else self.bundle/name
            entries.append({'name':name,'bytes':path.stat().st_size,'sha256':pack.digest(path)})
        canonical_receipt=self.bundle/'provenance/canonical-export-receipt.json'
        canonical_receipt.write_text(json.dumps({'files':entries}))
        self.manifest.update(mlt_source_frame_ranges=[[121,286],[288,3041],[15000,17229],[29985,32349]],
            attribution='cut-r36-attribution.txt',software_license_notice='licenses/application-MIT.txt',
            canonical_export_receipt_sha256=pack.digest(canonical_receipt),mlt_transformation=transformation)
        self.roles={name:'synthetic-test-only'for name in pack.REQUIRED_CANONICAL};self.reseal()
        values={'SOURCE_SHA':self.source_sha,'PROJECT_SHA':self.project_sha,'NATIVE_SHA':pack.digest(self.bundle/'interview-r36.mhte'),
                'EXPORT_SHA':pack.digest(canonical_receipt),'MIT_SHA':pack.digest(self.bundle/'licenses/application-MIT.txt')}
        self.pins=patch.multiple(pack,**values);self.pins.start();self.addCleanup(self.pins.stop)

    reseal=InterviewDeliveryTests.reseal

    def verify(self):return pack.verify_directory(self.bundle,canonical=True)

    def test_controlled_identity_fixture_exercises_strict_canonical_bindings(self):
        proof=self.verify()
        self.assertEqual(proof['files_verified'],len(pack.REQUIRED_CANONICAL))
        self.assertEqual(len(proof['mlt_source_frame_ranges']),4)

    def test_relocation_refuses_existing_destination_and_preserves_both(self):
        destination=self.directory/'existing';destination.mkdir();sentinel=destination/'preserve.txt';sentinel.write_text('keep')
        before=self.verify()['manifest_sha256']
        with self.assertRaisesRegex(ValueError,'must be new'):pack.relocate(self.bundle,destination)
        self.assertTrue(self.bundle.is_dir());self.assertEqual(sentinel.read_text(),'keep')
        self.assertEqual(self.verify()['manifest_sha256'],before)

    def test_resealed_deleted_attribution_cannot_pass_canonical_verification(self):
        (self.bundle/'cut-r36-attribution.txt').unlink();del self.roles['cut-r36-attribution.txt'];self.reseal()
        with self.assertRaisesRegex(ValueError,'canonical required members'):self.verify()

    def test_resealed_changed_video_cannot_replace_pinned_export(self):
        (self.bundle/'cut-r36.mp4').write_bytes(b'different exported video');self.reseal()
        with self.assertRaisesRegex(ValueError,'pinned canonical receipt'):self.verify()

    def test_resealed_changed_canonical_receipt_cannot_replace_external_pin(self):
        p=self.bundle/'provenance/canonical-export-receipt.json';p.write_text(p.read_text()+' ');self.reseal()
        with self.assertRaisesRegex(ValueError,'receipt bytes differ'):self.verify()

    def test_resealed_mlt_extra_semantics_rejected_after_restoring_resource(self):
        p=self.bundle/'cut-r36.mlt';tree=ET.parse(p);tree.getroot().set('extra','changed');tree.write(p,encoding='utf-8',xml_declaration=True);self.reseal()
        with self.assertRaisesRegex(ValueError,'differs beyond canonical'):self.verify()

    def test_resealed_changed_mit_notice_rejected(self):
        (self.bundle/'licenses/application-MIT.txt').write_text('Not the license grant');self.reseal()
        with self.assertRaisesRegex(ValueError,'MIT notice bytes differ'):self.verify()


if __name__=='__main__':unittest.main()
