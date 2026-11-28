"""Archive and verify a staged RAASID Windows distribution."""

import argparse
import json
import shutil
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from tools.verify_release_provenance import sha256_file, verify


def package(bundle: Path, destination: Path) -> Path:
    bundle = bundle.resolve(strict=True)
    destination = destination.resolve()
    if destination.is_relative_to(bundle):
        raise ValueError('The output directory must be outside the staged package.')

    exe = bundle / f'{bundle.name}.exe'
    for directory in ('_internal', 'OCR_Runtime'):
        if not (bundle / directory).is_dir():
            raise ValueError(f'Missing package directory: {directory}')
    manifest_path = bundle / 'RELEASE_MANIFEST.json'
    manifest = json.loads((bundle / '_internal/release_manifest.json').read_bytes())
    expected_name = f"RAASID-{manifest['application_version']}-Windows-x64"
    if bundle.name != expected_name or manifest['release_version'] != f"v{manifest['application_version']}":
        raise ValueError('The bundle name and embedded manifest must identify the same release.')
    manifest['canonical_artifact'] = {
        'filename': exe.name,
        'size_bytes': exe.stat().st_size,
        'sha256': sha256_file(exe),
    }

    root = Path(__file__).resolve().parents[1]
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / f'{bundle.name}.zip'
    checksum = destination / f'{archive.name}.sha256'
    installed_bundle = destination / bundle.name
    for target in (archive, checksum, installed_bundle):
        if target.exists():
            raise FileExistsError(target)

    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n',
                             encoding='utf-8', newline='\n')
    inventory = bundle / 'SHA256SUMS.txt'
    release_readme = (root / 'README-FIRST.txt').read_text(encoding='utf-8')
    (bundle / 'README-FIRST.txt').write_text(release_readme.replace('RAASID-*-Windows-x64.exe', exe.name),
                                           encoding='utf-8', newline='\n')
    files = {}
    for path in sorted(bundle.rglob('*')):
        if path.is_symlink():
            raise ValueError(f'Unexpected link in package: {path}')
        if not path.is_file() or path == inventory:
            continue
        relative = path.relative_to(bundle)
        if relative.parts[0] not in {
            '_internal', 'OCR_Runtime', exe.name, 'RELEASE_MANIFEST.json',
            'RELEASE_SOURCE_MANIFEST.json', 'PACKAGE_VERIFICATION.json', 'README-FIRST.txt',
        }:
            raise ValueError(f'Unexpected package entry: {relative}')
        if path.suffix.lower() in {'.db', '.db-wal', '.db-shm', '.sqlite', '.sqlite3', '.log'}:
            raise ValueError(f'Unexpected runtime data in package: {relative}')
        files[relative.as_posix()] = sha256_file(path)

    inventory.write_text(''.join(f'{digest}  {name}\n' for name, digest in files.items()),
                         encoding='utf-8', newline='\n')
    ok, errors = verify(exe, manifest_path, inventory)
    if not ok:
        raise ValueError('\n'.join(errors))
    files[inventory.name] = sha256_file(inventory)

    with TemporaryDirectory(prefix='raasid-pack-', dir=destination) as staging:
        pending = Path(staging) / archive.name
        with ZipFile(pending, 'x', compression=ZIP_DEFLATED, compresslevel=4) as zipped:
            for name in files:
                zipped.write(bundle / name, f'{bundle.name}/{name}')
        with ZipFile(pending) as zipped:
            for name, digest in files.items():
                with zipped.open(f'{bundle.name}/{name}') as stream:
                    if file_digest(stream, 'sha256').hexdigest() != digest:
                        raise ValueError(f'Archived content differs from staged content: {name}')
        digest = sha256_file(pending)
        pending.rename(archive)

    checksum.write_text(f'{digest}  {archive.name}\n', encoding='ascii', newline='\n')
    shutil.move(bundle, installed_bundle)
    print(f'Verified {len(files)} archived files')
    print(f'SHA-256 {digest}')
    return archive


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('bundle', type=Path, help='Staged onedir bundle with the embedded runtime manifest')
    parser.add_argument('destination', type=Path, help='Output folder for the archive and package')
    args = parser.parse_args()
    print(package(args.bundle, args.destination))
