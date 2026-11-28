"""Package unchanged CAMeL 1.6 primitives used by Phase 1, with explicit subset metadata.

This is not a full CAMeL Tools distribution. It excludes morphology, neural
components and their optional native dependencies; the original vendor is intact.
"""
import base64
import csv
import hashlib
import io
import json
from pathlib import Path
import zipfile


def main():
    root = Path(__file__).resolve().parents[1]
    vendor = root / 'vendor'
    folder = root / 'scratch/phase1-dependencies/wheels'
    name = 'arabic_camel_primitives-1.6.0+phase1'
    info = name + '.dist-info'
    sources = [vendor / 'camel_tools/__init__.py', vendor / 'camel_tools/VERSION',
               vendor / 'camel_tools/tokenizers/__init__.py', vendor / 'camel_tools/tokenizers/word.py']
    sources.extend(p for p in (vendor / 'camel_tools/utils').rglob('*')
                   if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc')
    # Compare every selected file with the original distribution RECORD.
    original = dict((row[0], row[1]) for row in csv.reader(io.StringIO(
        (vendor / 'camel_tools-1.6.0.dist-info/RECORD').read_text(encoding='utf-8'))))
    payload = {}
    upstream = {}
    for source in sources:
        relative = source.relative_to(vendor).as_posix()
        data = source.read_bytes()
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
        if original.get(relative) != 'sha256=' + digest:
            raise ValueError(f'CAMeL upstream RECORD mismatch: {relative}')
        payload[relative] = data
        upstream[relative] = hashlib.sha256(data).hexdigest()
    payload[info + '/METADATA'] = (
        'Metadata-Version: 2.1\nName: arabic-camel-primitives\nVersion: 1.6.0+phase1\n'
        'Summary: Unmodified CAMeL 1.6 normalization and word-tokenization subset for Phase 1\n'
        'License: MIT\nRequires-Python: >=3.13\nRequires-Dist: emoji==2.15.0\n'
        'Requires-Dist: regex==2026.2.28\nRequires-Dist: six==1.17.0\n\n'
        'Contains only CAMeL normalization/tokenizer primitives. No morphology or neural components.\n').encode()
    payload[info + '/WHEEL'] = b'Wheel-Version: 1.0\nGenerator: Phase1 reviewed subset packager\nRoot-Is-Purelib: true\nTag: py3-none-any\n'
    payload[info + '/licenses/LICENSE'] = (vendor / 'camel_tools-1.6.0.dist-info/licenses/LICENSE').read_bytes()
    payload[info + '/UPSTREAM_FILES.json'] = json.dumps(upstream, indent=2).encode()
    output = folder / (name + '-py3-none-any.whl')
    record = io.StringIO(newline='')
    writer = csv.writer(record)
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for relative, data in payload.items():
            archive.writestr(relative, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
            writer.writerow([relative, 'sha256=' + digest, len(data)])
        writer.writerow([info + '/RECORD', '', ''])
        archive.writestr(info + '/RECORD', record.getvalue())
    print(output)


if __name__ == '__main__':
    main()
