#!/bin/sh
# Offline, user-scoped installation. No package manager or network operation.
set -eu
if ! command -v python3 >/dev/null 2>&1; then
    echo 'Python 3.10 or newer must already be installed. This installer installs no system packages.' >&2
    exit 1
fi
exec python3 - "$0" "$@" <<'PY'
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shlex
import shutil
import subprocess
import sys
import tempfile


APP_SOURCE = Path(sys.argv[1]).resolve().parent


def digest(path):
    result = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def checked_source_files():
    manifest_path = APP_SOURCE / 'app-manifest.json'
    if not manifest_path.is_file():
        raise ValueError('app-manifest.json is missing. Extract the application archive produced by scripts/package_offline.py first.')
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    if not isinstance(manifest, dict) or manifest.get('schema_version') != 1 or not isinstance(manifest.get('files'), list):
        raise ValueError('Unsupported application manifest')
    required = {'LICENSE', 'THIRD_PARTY_NOTICES.md', 'README.md', 'install.sh',
                'magic_transcript_editor/__main__.py', 'magic_transcript_editor/server.py',
                'scripts/verify_model_pack.py', 'scripts/build_model_pack.py'}
    seen = set()
    for item in manifest['files']:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str):
            raise ValueError('Invalid application manifest entry')
        relative = PurePosixPath(item['path'])
        if relative.is_absolute() or '..' in relative.parts or item['path'] in seen:
            raise ValueError('Invalid or repeated application manifest path')
        if any(part in {'.git', '.env', 'data', 'node_modules', '__pycache__'} for part in relative.parts):
            raise ValueError('Forbidden application manifest path')
        path = APP_SOURCE / relative
        if path.is_symlink() or not path.is_file() or APP_SOURCE not in path.resolve().parents:
            raise ValueError('Required ordinary application file missing: ' + item['path'])
        if path.stat().st_size != item['size_bytes'] or digest(path) != item['sha256']:
            raise ValueError('Application checksum failed: ' + item['path'])
        seen.add(item['path'])
    if not required <= seen:
        raise ValueError('Application manifest omits required source files')
    return manifest


def prerequisites(browser):
    if sys.version_info < (3, 10):
        raise ValueError('Python 3.10 or newer must already be installed')
    if platform.system() != 'Linux' or platform.machine() != 'aarch64':
        raise ValueError('This supplied runtime targets Linux aarch64. Build and test a separate runtime for another platform.')
    release = platform.freedesktop_os_release()
    if release.get('ID') != 'ubuntu' or release.get('VERSION_ID') != '24.04':
        raise ValueError('The supplied installer targets Ubuntu 24.04 aarch64. Other operating-system installs have not been verified.')
    versions = {}
    for executable in ('ffmpeg', 'ffprobe'):
        path = shutil.which(executable)
        if path is None:
            raise ValueError(executable + ' must already be installed. No automatic apt, pip or network installation is performed.')
        completed = subprocess.run([path, '-version'], check=True, capture_output=True, text=True, timeout=20)
        versions[executable] = {'path': path, 'version': completed.stdout.splitlines()[0]}
    candidates = [browser] if browser else ['chromium', 'chromium-browser', 'firefox', 'google-chrome', 'google-chrome-stable']
    browser_path = next((path for candidate in candidates if candidate and (path := shutil.which(candidate))), None)
    if browser_path is None:
        raise ValueError('A browser must already be installed. Use --browser /path/to/browser if it is outside the standard command names.')
    # Keep the executable's name rather than resolving symlinks. For example,
    # /snap/bin/chromium dispatches through snap according to its argv[0].
    browser_path = os.path.abspath(browser_path)
    versions['browser'] = {'path': browser_path, 'launched_by_installer': False,
                           'selected_for_startup': True, 'launcher_argument': '--browser'}
    versions['python'] = {'path': str(Path(sys.executable).resolve()), 'version': platform.python_version()}
    versions['system'] = {'name': platform.system(), 'architecture': platform.machine(), 'distribution': release.get('PRETTY_NAME'), 'libc': platform.libc_ver()}
    return versions


def verify_pack(app, pack):
    completed = subprocess.run([sys.executable, str(app / 'scripts' / 'verify_model_pack.py'), '--pack-dir', str(pack)],
                               check=True, capture_output=True, text=True, timeout=120)
    return json.loads(completed.stdout)


def launcher_script(prefix, python, browser):
    # Every executable/path is one literal shell argument. The selected browser
    # is passed to the application, which launches it without a shell.
    return ('#!/bin/sh\nset -eu\ncd ' + shlex.quote(str(prefix / 'app')) + '\nexec ' +
            shlex.quote(str(python)) + ' -m magic_transcript_editor --model-pack ' +
            shlex.quote(str(prefix / 'model-pack')) + ' --data-dir ' +
            shlex.quote(str(prefix / 'data')) + ' --browser ' + shlex.quote(str(browser)) + ' "$@"\n')


def install(args):
    raw_prefix = args.prefix.expanduser()
    if raw_prefix.is_symlink():
        raise ValueError('Install into an ordinary new or empty directory, not a symbolic link')
    prefix = raw_prefix.resolve()
    pack = args.model_pack.expanduser().resolve()
    if prefix == APP_SOURCE or prefix in APP_SOURCE.parents or prefix == pack or prefix in pack.parents:
        raise ValueError('The installation prefix must not contain or replace the source application or model pack')
    if prefix.exists() and (not prefix.is_dir() or any(prefix.iterdir())):
        raise ValueError('The installation prefix must be new or empty. Existing installations and projects are never overwritten.')
    app_manifest = checked_source_files()
    versions = prerequisites(args.browser)
    source_pack_verification = verify_pack(APP_SOURCE, pack)
    pack_manifest = json.loads((pack / 'manifest.json').read_text(encoding='utf-8'))
    prefix.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.' + prefix.name + '.install-', dir=prefix.parent) as temporary:
        staged = Path(temporary) / 'install'
        staged_app, staged_pack = staged / 'app', staged / 'model-pack'
        staged_app.mkdir(parents=True)
        staged.chmod(0o700)
        staged_pack.mkdir()
        for item in app_manifest['files']:
            destination = staged_app / item['path']
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(APP_SOURCE / item['path'], destination)
            if digest(destination) != item['sha256']:
                raise ValueError('Installed application checksum failed: ' + item['path'])
        shutil.copy2(APP_SOURCE / 'app-manifest.json', staged_app / 'app-manifest.json')
        for item in pack_manifest['files']:
            destination = staged_pack / item['path']
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pack / item['path'], destination)
        shutil.copy2(pack / 'manifest.json', staged_pack / 'manifest.json')
        copied_pack_verification = verify_pack(staged_app, staged_pack)
        # Import/startup syntax is checked without starting a server or browser.
        subprocess.run([sys.executable, '-m', 'magic_transcript_editor', '--help'], cwd=staged_app,
                       check=True, capture_output=True, text=True, timeout=20)
        launcher = staged / 'magic-transcript-editor'
        launcher.write_text(launcher_script(prefix, Path(sys.executable).resolve(), versions['browser']['path']),
                            encoding='utf-8')
        launcher.chmod(0o755)
        (staged / 'data').mkdir(mode=0o700)
        receipt = {'schema_version': 1, 'product': 'Magic Transcript Editor by Magic Hour',
                   'installed_at_utc': datetime.now(timezone.utc).isoformat(), 'prefix': str(prefix),
                   'application_manifest_sha256': digest(APP_SOURCE / 'app-manifest.json'),
                   'model_manifest_sha256': digest(staged_pack / 'manifest.json'), 'prerequisites': versions,
                   'source_pack_integrity': source_pack_verification['file_integrity'],
                   'installed_pack_integrity': copied_pack_verification['file_integrity'],
                   'application_files_copied': len(app_manifest['files']), 'application_import_help': 'passed',
                   'project_data_copied': False, 'network_installation': 'none', 'system_packages_installed': [],
                   'workflow_verification': 'Separate full offline workflow receipt required'}
        (staged / 'installation-receipt.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')
        if prefix.exists():
            prefix.rmdir()  # Only the explicitly supplied, still-empty directory.
        os.replace(staged, prefix)
    print('Installed local application and verified model pack at ' + str(prefix))
    print('Launch: ' + shlex.quote(str(prefix / 'magic-transcript-editor')))
    print('Projects: ' + str(prefix / 'data'))
    print('No system packages were installed and no network operation was performed.')


parser = argparse.ArgumentParser(prog='install.sh', description='Install a verified Magic Transcript Editor application/model pair without network access.')
parser.add_argument('--prefix', type=Path, required=True, help='New or empty user-writable installation directory')
parser.add_argument('--model-pack', type=Path, default=APP_SOURCE.parent / 'model-pack', help='Already extracted, verified model-pack directory')
parser.add_argument('--browser', help='Already installed browser command or absolute executable path')
args = parser.parse_args(sys.argv[2:])
try:
    install(args)
except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
    print('Offline installation failed: ' + str(error), file=sys.stderr)
    raise SystemExit(1)
PY
