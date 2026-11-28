"""Copy a local Tesseract PE dependency closure into a NEW offline runtime folder."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pefile


def bundle(source, output):
    source = source.resolve(strict=True)
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    pending = ['tesseract.exe']
    names = set()
    while pending:
        name = pending.pop()
        if name.lower() in names:
            continue
        names.add(name.lower())
        executable = pefile.PE(str(source / name), fast_load=True)
        try:
            executable.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_IMPORT']])
            for entry in getattr(executable, 'DIRECTORY_ENTRY_IMPORT', []):
                dependency = entry.dll.decode('ascii')
                if (source / dependency).is_file():
                    pending.append(dependency)
        finally:
            executable.close()
        shutil.copy2(source / name, output / name)
    # Preserve all attribution/license documentation supplied with this local runtime.
    if not (source / 'doc/LICENSE').is_file():
        raise ValueError('Local runtime is missing its supplied license documentation')
    shutil.copytree(source / 'doc', output / 'doc')
    windows = Path(os.environ['SystemRoot'])
    env = {**os.environ, 'PATH': os.pathsep.join((str(output), str(windows / 'System32'), str(windows)))}
    checked = subprocess.run([str(output / 'tesseract.exe'), '--version'], env=env,
                             capture_output=True, timeout=20, check=True,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    files = {}
    for file in output.rglob('*'):
        if file.is_file():
            with file.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            files[file.relative_to(output).as_posix()] = {'sha256': digest, 'bytes': file.stat().st_size}
    manifest = {'purpose': 'Offline native OCR runtime copied without modifying the installed provider',
                'origin': str(source), 'version_output': (checked.stdout + checked.stderr).decode('utf-8', 'replace'),
                'scope': 'PE import closure and original supplied documentation; no models (models are in EXE)',
                'files': files}
    (output / 'NATIVE_MANIFEST.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'Verified {len(names)} local native runtime files: {output}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('output', type=Path)
    options = parser.parse_args()
    bundle(options.source, options.output)
