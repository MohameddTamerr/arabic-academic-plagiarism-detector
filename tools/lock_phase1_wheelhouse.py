"""Write hash-locked requirements and an inventory for a complete offline wheelhouse."""
import hashlib
from pathlib import Path
import sys

from packaging.utils import canonicalize_name, parse_wheel_filename


def main():
    folder = Path(sys.argv[1]).resolve()
    root = Path(__file__).resolve().parents[1]
    entries = {}
    hashes = []
    for wheel in sorted(folder.glob('*.whl')):
        name, version, _, _ = parse_wheel_filename(wheel.name)
        key = canonicalize_name(name)
        if key in entries:
            raise ValueError(f'Multiple wheels for {key}: curate one target Windows/Python version')
        digest = hashlib.file_digest(wheel.open('rb'), 'sha256').hexdigest()
        entries[key] = f'{key}=={version} --hash=sha256:{digest}\n'
        hashes.append(f'{digest}  {wheel.name}\n')
    if not entries:
        raise ValueError('Empty wheelhouse')
    header = ('# Windows AMD64 CPython 3.13 Phase 1 build/test environment.\n'
              '# Install offline with --no-index --require-hashes. See REBUILT_WHEELS.json\n'
              '# for locally reconstructed installed payloads; these are not publisher-wheel claims.\n')
    (root / 'requirements-phase1.lock.txt').write_text(header + ''.join(entries[key] for key in sorted(entries)), encoding='utf-8')
    (folder / 'SHA256SUMS.txt').write_text(''.join(hashes), encoding='ascii')
    print(f'Locked {len(entries)} wheels')


if __name__ == '__main__':
    main()
