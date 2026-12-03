#!/usr/bin/env python3
"""Prepare and relocate a local r36 interview handoff; never publish or install."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import tempfile
import time
import xml.etree.ElementTree as ET
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE_SHA = 'e0f2f50065a8cbd9dfd3560bfb9f28443a030f1b249e2a3897c8edaf24f4565f'
NATIVE_SHA = '13be7f7d2a372c822b1c760e9e17fb9728cb623eaf7ce5645a2ecd39a6c3f144'
PROJECT_SHA = 'f446e6e32f87a44f74240832457898cef0311ba02285d295dedf760287f44d0c'
EXPORT_SHA = 'ac75de9efa48a2859d930e0f986ffa860d980dfe467c0ce0a0b9b182580532ec'
MAX_ADDITIONAL = 1024 ** 3
MIN_FREE = 100 * 1024 ** 3
CANONICAL_EXPORT_NAMES = {'cut-r36.mp4','cut-r36.wav','cut-r36.srt','cut-r36.mlt','cut-r36-markers.csv','cut-r36-attribution.txt'}
PROVENANCE_NAMES = ('fixture-manifest.json','source-license-notes.md','source-license-commons-api.json',
                    'source-license-youtube-primary.json','source-license-download-receipt.json','target-cut-amendment.md')
REQUIRED_CANONICAL = CANONICAL_EXPORT_NAMES | {'media/source.mp4','interview-r36.mhte','README.txt',
    'licenses/application-MIT.txt','provenance/canonical-export-receipt.json'} | {'provenance/'+name for name in PROVENANCE_NAMES}
MIT_SHA = '2e1fda9ef38f7871f4e65aac450c38b84a3c72166d71d0fce1a44e81c4b16169'


def now(): return datetime.now(timezone.utc).isoformat()
def require(condition, message):
    if not condition: raise ValueError(message)


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(1024 * 1024): h.update(block)
    return h.hexdigest()


def safe_member(name):
    path = PurePosixPath(name)
    require(isinstance(name, str) and name and not path.is_absolute() and '..' not in path.parts
            and '\\' not in name and '\x00' not in name and path.as_posix() == name,
            'Unsafe bundle member')
    return path


def ordinary(root, name):
    relative = safe_member(name)
    current = Path(root)
    for part in relative.parts:
        current = current / part
        require(not current.is_symlink(), 'Bundle member may not follow a symlink')
    require(current.is_file(), 'Bundle member is not an ordinary file: ' + name)
    return current


def bounded_json(path, maximum=1024 * 1024):
    with Path(path).open('rb') as stream:
        raw = stream.read(maximum + 1)
    require(len(raw) <= maximum, 'Bundle metadata is too large')
    return json.loads(raw)


def portable_identity(path):
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        require(len(names) == len(set(names)) and {'project.json', 'media/source.mp4', 'checksums.json'} <= set(names),
                'Native project members are missing or repeated')
        for name in names: safe_member(name)
        require(archive.getinfo('project.json').file_size <= 20_000_000
                and archive.getinfo('checksums.json').file_size <= 65536,
                'Native project metadata exceeds its bound')
        project_bytes = archive.read('project.json')
        project = json.loads(project_bytes)
        checksums = json.loads(archive.read('checksums.json'))
        require(set(checksums) == {'project.json', 'media/source.mp4'}, 'Unexpected native checksum table')
        for name, expected in checksums.items():
            with archive.open(name) as stream:
                actual = hashlib.file_digest(stream, 'sha256').hexdigest()
            require(actual == expected, 'Native project checksum mismatch: ' + name)
        require(project['media']['file'] == 'media/source.mp4'
                and project['media']['sha256'] == checksums['media/source.mp4'], 'Native project source identity differs')
    return {'project': project, 'project_sha256': hashlib.sha256(project_bytes).hexdigest(), 'checksums': checksums}


def rewrite_mlt(source, destination):
    """Change only the copied document's root and original-source resource."""
    tree = ET.parse(source)
    root = tree.getroot()
    resource = tree.findall(".//chain[@id='source']/property[@name='resource']")
    require(root.tag == 'mlt' and len(resource) == 1, 'Expected one original-source MLT chain')
    original_root, original_resource = root.get('root'), resource[0].text
    root.attrib.pop('root', None)
    resource[0].text = 'media/source.mp4'
    tree.write(destination, encoding='utf-8', xml_declaration=True)
    # Independent semantic comparison permits only those two changes.
    comparison = ET.parse(destination)
    if original_root is None: comparison.getroot().attrib.pop('root', None)
    else: comparison.getroot().set('root', original_root)
    comparison.find(".//chain[@id='source']/property[@name='resource']").text = original_resource
    require(ET.canonicalize(ET.tostring(comparison.getroot(), encoding='unicode'))
            == ET.canonicalize(ET.tostring(ET.parse(source).getroot(), encoding='unicode')),
            'Portable MLT changed content beyond root/resource')
    return {'canonical_root': original_root, 'canonical_resource': original_resource,
            'portable_root': None, 'portable_resource': 'media/source.mp4',
            'canonical_sha256': digest(source), 'portable_sha256': digest(destination)}


def canonical_inputs(repo=ROOT):
    repo = Path(repo)
    project_dir = repo/'data/projects/bef20b29eb544d18'
    exports = project_dir/'exports'
    native = repo/'evidence/amended-cut-ui/magic-transcript-editor-five-minute.mhte'
    source = repo/'benchmark/fixture-30m.mp4'
    receipt_path = exports/'cut-r36-export.json'
    for path, expected in ((source, SOURCE_SHA), (native, NATIVE_SHA),
                           (project_dir/'project.json', PROJECT_SHA), (receipt_path, EXPORT_SHA)):
        require(not path.is_symlink() and path.is_file() and digest(path) == expected,
                'Canonical input identity changed: ' + str(path))
    receipt = bounded_json(receipt_path)
    require(receipt['project_id'] == 'bef20b29eb544d18' and receipt['revision'] == 36
            and receipt['source_sha256'] == SOURCE_SHA and len(receipt['files']) == 6,
            'Expected the completed six-file r36 export')
    inputs = [(source, 'media/source.mp4', 'original-interview'),
              (native, 'interview-r36.mhte', 'native-editable-project'),
              (receipt_path, 'provenance/canonical-export-receipt.json', 'canonical-export-provenance'),
              (repo/'LICENSE', 'licenses/application-MIT.txt', 'application-license-notice')]
    for entry in receipt['files']:
        path = ordinary(exports, entry['name'])
        require(path.stat().st_size == entry['bytes'] and digest(path) == entry['sha256'],
                'Canonical completed export changed: ' + entry['name'])
        inputs.append((path, entry['name'], 'portable-mlt' if path.suffix == '.mlt' else 'exported-interview'))
    for name in PROVENANCE_NAMES:
        inputs.append((ordinary(repo/'benchmark', name), 'provenance/' + name, 'media-license-and-source-provenance'))
    identity = portable_identity(native)
    require(identity['project_sha256'] == PROJECT_SHA and identity['checksums']['media/source.mp4'] == SOURCE_SHA,
            'Canonical native project differs from original source/project bytes')
    payload_bytes = sum(path.stat().st_size for path, _, _ in inputs) + 65536
    require(payload_bytes <= MAX_ADDITIONAL, 'Handoff would exceed its 1 GiB additional-payload bound')
    return inputs, receipt, identity, payload_bytes


def file_table(bundle, roles):
    return [{'path': name, 'size_bytes': ordinary(bundle, name).stat().st_size,
             'sha256': digest(ordinary(bundle, name)), 'role': role,
             'license': ('MIT' if role in {'application-license-notice','handoff-instructions'} else
                         'Provenance evidence; no new rights asserted' if role in {'canonical-export-provenance','media-license-and-source-provenance'} else
                         'CC-BY-3.0 interview and derived media/transcript')}
            for name, role in sorted(roles.items())]


def seal(bundle, manifest):
    path = Path(bundle)/'handoff-manifest.json'
    path.write_text(json.dumps(manifest, indent=2) + '\n')
    names = sorted([entry['path'] for entry in manifest['files']] + ['handoff-manifest.json'])
    (Path(bundle)/'SHA256SUMS').write_text(''.join(digest(Path(bundle)/name) + '  ' + name + '\n' for name in names))


def verify_directory(bundle, *, canonical=True):
    bundle = Path(bundle).resolve()
    manifest = bounded_json(ordinary(bundle, 'handoff-manifest.json'))
    require(manifest.get('schema_version') == 1 and manifest.get('media_license') == 'CC-BY-3.0'
            and manifest.get('application_license') == 'MIT' and manifest.get('application_payload_included') is False
            and manifest.get('model_pack_included') is False, 'Unexpected license/payload manifest')
    names = [entry['path'] for entry in manifest['files']]
    require(len(names) == len(set(names)), 'Repeated manifest member')
    if canonical:
        require(set(names) == REQUIRED_CANONICAL, 'Bundle does not have the exact canonical required members')
        require(manifest.get('attribution') == 'cut-r36-attribution.txt'
                and manifest.get('software_license_notice') == 'licenses/application-MIT.txt',
                'Canonical attribution/license notice targets differ')
    expected = set(names) | {'handoff-manifest.json', 'SHA256SUMS'}
    actual = {path.relative_to(bundle).as_posix() for path in bundle.rglob('*') if path.is_file() or path.is_symlink()}
    require(actual == expected, 'Bundle has missing or unexpected files')
    for entry in manifest['files']:
        path = ordinary(bundle, entry['path'])
        require(path.stat().st_size == entry['size_bytes'] and digest(path) == entry['sha256'],
                'Bundle member checksum mismatch: ' + entry['path'])
    table = ordinary(bundle, 'SHA256SUMS').read_text().splitlines()
    require(len(table) == len(names) + 1, 'Incomplete SHA256SUMS table')
    checksums = {}
    for line in table:
        value, separator, name = line.partition('  ')
        require(separator and name not in checksums and name in expected - {'SHA256SUMS'}
                and len(value) == 64 and all(c in '0123456789abcdef' for c in value), 'Malformed SHA256SUMS entry')
        checksums[name] = value
        require(digest(ordinary(bundle, name)) == value, 'SHA256SUMS mismatch')
    require(set(checksums) == expected - {'SHA256SUMS'}, 'Incomplete SHA256SUMS names')
    mlt = ET.parse(bundle/'cut-r36.mlt')
    resources = mlt.findall(".//chain[@id='source']/property[@name='resource']")
    require(mlt.getroot().get('root') is None and len(resources) == 1 and resources[0].text == 'media/source.mp4',
            'MLT must use only the bundle-relative original source')
    all_resources = [node.text for node in mlt.findall(".//property[@name='resource']")]
    require(all(value in {'media/source.mp4','0'} for value in all_resources), 'MLT contains another or external resource')
    original = ordinary(bundle, resources[0].text)
    require(digest(original) == manifest['source_sha256'], 'Relocated original source checksum differs')
    clip_nodes = mlt.findall(".//playlist[@id='playlist0']/entry")
    require(all(node.get('producer') == 'source' for node in clip_nodes), 'MLT clip uses a different producer')
    entries = [(int(x.get('in')), int(x.get('out'))) for x in clip_nodes]
    require(entries == [tuple(x) for x in manifest['mlt_source_frame_ranges']], 'Portable MLT clips differ from manifest')
    native = portable_identity(bundle/'interview-r36.mhte')
    require(native['project_sha256'] == manifest['native_project_json_sha256']
            and native['checksums']['media/source.mp4'] == manifest['source_sha256'], 'Native project differs from handoff manifest')
    if canonical:
        canonical_receipt = ordinary(bundle, 'provenance/canonical-export-receipt.json')
        require(digest(canonical_receipt) == EXPORT_SHA, 'Bundled canonical export receipt bytes differ')
        exported = bounded_json(canonical_receipt)
        require({entry['name'] for entry in exported['files']} == CANONICAL_EXPORT_NAMES
                and len(exported['files']) == 6, 'Canonical export receipt must name the six expected files')
        for entry in exported['files']:
            if entry['name'] == 'cut-r36.mlt': continue
            actual_export = ordinary(bundle, entry['name'])
            require(actual_export.stat().st_size == entry['bytes'] and digest(actual_export) == entry['sha256'],
                    'Copied export differs from the pinned canonical receipt: '+entry['name'])
        restored = ET.parse(bundle/'cut-r36.mlt')
        transformation = manifest['mlt_transformation']
        if transformation['canonical_root'] is None: restored.getroot().attrib.pop('root', None)
        else: restored.getroot().set('root', transformation['canonical_root'])
        restored.find(".//chain[@id='source']/property[@name='resource']").text = transformation['canonical_resource']
        restored_sha = hashlib.sha256(ET.tostring(restored.getroot(), encoding='utf-8', xml_declaration=True)).hexdigest()
        canonical_mlt = next(entry for entry in exported['files'] if entry['name'] == 'cut-r36.mlt')
        require(restored_sha == canonical_mlt['sha256'], 'Portable MLT differs beyond canonical root/resource changes')
        require(digest(ordinary(bundle, 'licenses/application-MIT.txt')) == MIT_SHA, 'Application MIT notice bytes differ')
        require(entries == [(121,286),(288,3041),(15000,17229),(29985,32349)], 'Canonical MLT source ranges differ')
        require(manifest['source_sha256'] == SOURCE_SHA and manifest['native_project_json_sha256'] == PROJECT_SHA
                and digest(bundle/'interview-r36.mhte') == NATIVE_SHA and manifest['canonical_export_receipt_sha256'] == EXPORT_SHA,
                'Handoff does not contain the exact canonical r36 inputs')
    return {'verified_at_utc': now(), 'bundle': str(bundle), 'manifest_sha256': digest(bundle/'handoff-manifest.json'),
            'files_verified': len(names), 'payload_bytes': sum(x['size_bytes'] for x in manifest['files']),
            'source': str(original), 'source_sha256': digest(original), 'mlt_source_frame_ranges': entries,
            'native_project_checksums_verified': len(native['checksums']),
            'scope': 'File/hash/license structure and local relative paths; native editor proof is separate'}


def build(output, repo=ROOT):
    output = Path(output).expanduser().absolute()
    require(not output.exists() and not output.is_symlink(), 'Candidate output must not exist')
    inputs, exported, native, estimate = canonical_inputs(repo)
    output.parent.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(output.parent).free
    require(free - estimate >= MIN_FREE, 'Insufficient space to preserve the 100 GiB reserve; no cleanup performed')
    before = {str(path): digest(path) for path, _, _ in inputs}
    roles = {}
    with tempfile.TemporaryDirectory(prefix='.interview-package-', dir=output.parent) as temporary:
        staged = Path(temporary)/'handoff';staged.mkdir();transform = None
        for source, name, role in inputs:
            destination = staged/name;destination.parent.mkdir(parents=True, exist_ok=True)
            if role == 'portable-mlt': transform = rewrite_mlt(source, destination)
            else:
                shutil.copyfile(source, destination)
                require((source.stat().st_dev, source.stat().st_ino) != (destination.stat().st_dev, destination.stat().st_ino),
                        'Independent bundle copies must not hardlink canonical inputs')
                require(digest(destination) == before[str(source)], 'Copied input bytes changed')
            roles[name] = role
        readme = staged/'README.txt'
        readme.write_text('Magic Transcript Editor by Magic Hour — local interview handoff candidate\n\n'
            'Open interview-r36.mhte in the tested local editor. It includes its original media.\n'
            'Open cut-r36.mlt in Shotcut; keep media/source.mp4 beside it in this folder.\n'
            'MLT contains four original-source clips, 300.60 seconds / 7,515 frames at25fps.\n'
            'MP4/WAV/SRT/markers/attribution are copied from the completed r36 export.\n'
            'The MLT copy changes only root and resource to relative paths; its own hash is in the handoff manifest.\n'
            'The canonical export receipt in provenance records the original absolute-path MLT hash.\n'
            'Verify SHA256SUMS after copying the whole folder. Native relocation evidence is separate.\n\n'
            'Interview and derived transcript/media: CC BY3.0; retain cut-r36-attribution.txt and provenance.\n'
            'The editor software is MIT; that license does not replace the interview license.\n'
            'Application/model archives are not included in this candidate. Final offline-install proof is separate.\n'
            'Inferred speaker labels and reference-supported text correction are not human listening/ASR parity claims.\n'
            'Pinned Shotcut lacks native SRT import. SRT is a separate editable UTF-8 sidecar.\n')
        roles['README.txt'] = 'handoff-instructions'
        manifest = {'schema_version':1, 'created_at_utc':now(), 'status':'local_candidate_native_relocation_evidence_separate',
            'source_sha256':SOURCE_SHA, 'native_project_json_sha256':PROJECT_SHA,
            'canonical_native_sha256':NATIVE_SHA, 'canonical_export_receipt_sha256':EXPORT_SHA,
            'media_license':'CC-BY-3.0', 'media_license_url':'https://creativecommons.org/licenses/by/3.0/',
            'application_license':'MIT', 'application_payload_included':False, 'model_pack_included':False,
            'attribution':'cut-r36-attribution.txt', 'software_license_notice':'licenses/application-MIT.txt',
            'expected_seconds':300.6, 'expected_video_frames':7515, 'fps_fraction':'25/1',
            'expected_wav_samples_48k':14428800,
            'mlt_source_frame_ranges':[[121,286],[288,3041],[15000,17229],[29985,32349]],
            'retained_ranges':exported['ranges'], 'mlt_transformation':transform,
            'capacity_before':{'available_bytes':free,'minimum_free_bytes':MIN_FREE,'estimated_additional_bytes':estimate},
            'files':file_table(staged,roles)}
        seal(staged,manifest);verify_directory(staged)
        require(all(digest(path) == expected for path, expected in before.items()), 'Canonical input changed during packaging')
        os.rename(staged,output)
    require(shutil.disk_usage(output.parent).free >= MIN_FREE, '100 GiB reserve fell during packaging; candidate retained')
    return verify_directory(output)


def relocate(bundle, destination):
    bundle, destination = Path(bundle).resolve(), Path(destination).expanduser().absolute()
    before = verify_directory(bundle)
    require(not destination.exists() and not destination.is_symlink() and bundle not in destination.parents,
            'Relocation destination must be new and outside the old bundle')
    destination.parent.mkdir(parents=True, exist_ok=True)
    os.rename(bundle,destination)  # Same-filesystem rename only; never create a second media copy.
    after = verify_directory(destination)
    require(not bundle.exists() and not (bundle/'media/source.mp4').exists(), 'Old bundle location remains')
    require(before['manifest_sha256'] == after['manifest_sha256'], 'Relocation changed bundle bytes')
    return {'moved_at_utc':now(),'old_location':str(bundle),'old_location_absent':True,'before':before,'after':after}


def capture_native(bundle, evidence):
    bundle, evidence = Path(bundle).resolve(), Path(evidence).absolute()
    verified = verify_directory(bundle)
    require(not evidence.exists(), 'Native evidence directory must be new')
    spec=importlib.util.spec_from_file_location('owned_shotcut_delivery_helper',ROOT/'scripts/verify_shotcut.py')
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    helper_sha=digest(ROOT/'scripts/verify_shotcut.py')
    original_command=helper.command
    def settled_native_command(arguments, *args, **kwargs):
        value=original_command(arguments,*args,**kwargs)
        # Let the native seek/selection settle before reading another clip's
        # Properties; this changes no project data or control semantics.
        if len(arguments)>2 and arguments[:2]==['xdotool','key'] and arguments[-1] in {'Return','ctrl+space'}:
            time.sleep(.45)
        return value
    helper.command=settled_native_command
    evidence.mkdir(parents=True)
    receipt=helper.capture(bundle/'cut-r36.mlt',evidence,'relocated-r36',8,joins=True,edit_proof=False)
    after=verify_directory(bundle)
    require(verified['manifest_sha256']==after['manifest_sha256'],'Native open changed the portable bundle')
    result={'captured_at_utc':now(),'status':'captured_pending_visual_review','helper_sha256':helper_sha,
            'bundle':verified,'native_receipt':str(receipt),'bundle_unchanged':True,
            'native_seek_selection_settle_seconds':.45,
            'scope':'Actual native opening, clip Properties and sampled play in owned Xvfb; visual review required; no listening'}
    (evidence/'delivery-native-capture.json').write_text(json.dumps(result,indent=2)+'\n')
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    mode=parser.add_mutually_exclusive_group(required=True)
    for name in ('plan','build','verify','relocate','native'):mode.add_argument('--'+name,action='store_true')
    parser.add_argument('--bundle',type=Path);parser.add_argument('--output',type=Path);parser.add_argument('--evidence',type=Path)
    args=parser.parse_args()
    if args.plan:
        inputs,_,_,estimate=canonical_inputs();result={'plan_only':True,'inputs':[{'source':str(p),'member':n,'role':r}for p,n,r in inputs],
             'estimated_additional_bytes':estimate,'maximum_additional_bytes':MAX_ADDITIONAL,'copies_created':0,'publication':'none'}
    elif args.build:
        require(args.output is not None,'--build requires --output');result=build(args.output)
    else:
        require(args.bundle is not None,'This mode requires --bundle')
        if args.verify:result=verify_directory(args.bundle)
        elif args.relocate:
            require(args.output is not None,'--relocate requires --output');result=relocate(args.bundle,args.output)
        else:
            require(args.evidence is not None,'--native requires --evidence');result=capture_native(args.bundle,args.evidence)
    print(json.dumps(result,indent=2));return 0


if __name__=='__main__':raise SystemExit(main())
