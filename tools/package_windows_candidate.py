"""Freeze and build a side-by-side Windows CPU release candidate."""

import argparse
from datetime import datetime, timezone
from importlib.metadata import distributions, version
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
from packaging.requirements import Requirement

from tools.stage8l_freeze_candidate import freeze
from tools.verify_release_provenance import sha256_file, verify


EXE_NAME = 'Arabic-Plagiarism-System-Windows8GB-RC'


def write_json(path, data):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def package(output, dependency_site=None):
    if sys.platform != 'win32' or platform.machine().upper() != 'AMD64' or sys.version_info[:2] != (3, 13):
        raise ValueError('Use the Windows AMD64 CPython 3.13 build environment matching vendor DLLs.')
    if dependency_site is None or sys.prefix == sys.base_prefix:
        raise ValueError('Use an isolated venv and --dependency-site pointing to its verified site-packages.')
    if Path(dependency_site).resolve() != (Path(sys.prefix) / 'Lib/site-packages').resolve():
        raise ValueError('Dependency snapshot must use the same venv that passes pip check and runs the compiler.')
    environment_config = (Path(sys.prefix) / 'pyvenv.cfg').read_text(encoding='utf-8').lower()
    if 'include-system-site-packages = false' not in environment_config:
        raise ValueError('Release venv must not inherit shared system packages.')
    lockfile = Path(__file__).resolve().parents[1] / 'requirements-phase1.lock.txt'
    pinned_versions = {}
    for line in lockfile.read_text(encoding='utf-8').splitlines():
        if not line.strip() or line.startswith('#'):
            continue
        requirement = Requirement(line.split(' --hash=', 1)[0])
        installed = version(requirement.name)
        if installed not in requirement.specifier:
            raise ValueError(f'Build dependency differs from the reviewed lock: {requirement.name}')
        pinned_versions[requirement.name] = installed
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    source = output / 'source'
    if dependency_site:
        # Metadata check is a build gate, never just a logged recommendation.
        subprocess.run([sys.executable, '-m', 'pip', 'check'], check=True)
    snapshot = freeze(source, dependency_site=dependency_site)
    source_manifest = source / 'STAGE8L_SOURCE_MANIFEST.json'
    metadata_dir = output / 'metadata'
    metadata_dir.mkdir()
    metadata = metadata_dir / 'release_manifest.json'
    release_source = json.loads((source / 'release_source_manifest.json').read_bytes())
    critical_hashes = release_source['critical_file_hashes_sha256']
    mismatches = [name for name, digest in critical_hashes.items()
                  if snapshot['files'].get(name, {}).get('sha256') != digest]
    if not critical_hashes or mismatches:
        raise ValueError(f'Release source manifest does not match the frozen inputs: {mismatches}')
    vendor_versions = {item.metadata['Name'].lower(): item.version for item in
                       distributions(path=[str(source / 'vendor')]) if item.metadata['Name']}
    core_versions = {
        name: vendor_versions[name] if name in vendor_versions else version(name)
        for name in ('pyinstaller', 'flask', 'sqlalchemy', 'waitress', 'onnxruntime', 'fastembed',
                     'numpy', 'scipy', 'scikit-learn')
    }
    manifest = {
        'release_version': release_source['release_version'],
        'build_timestamp': datetime.now(timezone.utc).isoformat(),
        'application_version': release_source['application_version'],
        'engine_version': release_source['engine_version'],
        'readiness_verdict': 'Windows validation candidate. Target 8 GB acceptance pending.',
        'ai_validation_status': 'no_validated_model',
        'git_head': snapshot['git_head'],
        'source_manifest_sha256': sha256_file(source_manifest),
        'dependency_lock_sha256': sha256_file(lockfile),
        'locked_dependencies': pinned_versions,
        'build_environment': {'platform': platform.platform(), 'python': platform.python_version(),
                              **core_versions},
        'critical_file_hashes_sha256': critical_hashes,
    }
    write_json(metadata, manifest)
    subprocess.run([
        sys.executable, '-c',
        'from pathlib import Path; import sys; from tools.build_single_exe import build_single_exe; '
        'build_single_exe(output_name=sys.argv[1], dist_dir=Path(sys.argv[2]), '
        'manifest_file=Path(sys.argv[3]), terminate_running=False)',
        EXE_NAME, str(output), str(metadata),
    ], cwd=source, env={**os.environ, 'ARABIC_APP_DATA_DIR': str(output / 'build-data'),
                        'PYINSTALLER_CONFIG_DIR': str(output / 'pyinstaller-cache')}, check=True)

    exe = output / f'{EXE_NAME}.exe'
    digest = sha256_file(exe)
    manifest['canonical_artifact'] = {'filename': exe.name, 'size_bytes': exe.stat().st_size, 'sha256': digest}
    final_manifest = output / 'RELEASE_MANIFEST.json'
    checksums = output / 'SHA256SUMS.txt'
    write_json(final_manifest, manifest)
    with checksums.open('x', encoding='ascii') as stream:
        stream.write(f'{digest}  {exe.name}\n')
    ok, errors = verify(exe, final_manifest, checksums)
    if not ok:
        raise RuntimeError('; '.join(errors))
    print(f'Verified candidate: {exe}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='New directory for the build and verification files')
    parser.add_argument('--dependency-site', type=Path, help='Verified isolated environment site-packages')
    options = parser.parse_args()
    package(options.output, dependency_site=options.dependency_site)
