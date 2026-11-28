"""Reconstruct installed dependency wheels offline, preserving the installed payload.

These are local reproducibility artifacts, not claimed to be original publisher
wheels. Existing installations are read only. Newly resolved versions still need
their own wheel. Every included installed file must match its RECORD hash.
"""
import base64
import csv
import hashlib
from importlib.metadata import distributions
import io
import json
from pathlib import Path
import zipfile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name


def main():
    root = Path(__file__).resolve().parents[1]
    work = root / 'scratch/phase1-dependencies'
    wheels = work / 'wheels'
    wheels.mkdir(exist_ok=True)
    prior_path = work / 'REBUILT_WHEELS.json'
    prior = json.loads(prior_path.read_text(encoding='utf-8')) if prior_path.is_file() else {}
    prior_entries = {entry['filename']: entry for entry in prior.get('rebuilt', [])}
    available = {}
    for group in (distributions(), distributions(path=[str(root / 'vendor')])):
        for dist in group:
            name = dist.metadata.get('Name')
            if name:
                available[canonicalize_name(name)] = dist
    desired = dict(line.strip().split('==') for line in (work / 'constraints.txt').read_text().splitlines())
    pending = [Requirement(line) for line in (work / 'requirements.in').read_text().splitlines()]
    seen = set()
    report = {'purpose': 'Locally reconstructed wheels; original installed payload checked against RECORD',
              'rebuilt': [], 'needs_download': [], 'errors': [], 'prior_issues': prior.get('errors', [])}
    while pending:
        requirement = pending.pop()
        name = canonicalize_name(requirement.name)
        if name in seen:
            continue
        seen.add(name)
        dist = available.get(name)
        if not dist or (name in desired and desired[name] != dist.version):
            report['needs_download'].append(f'{name}=={desired[name]}' if name in desired else name)
            continue
        for raw in dist.requires or []:
            dependency = Requirement(raw)
            if dependency.marker is None or dependency.marker.evaluate({'extra': ''}):
                pending.append(dependency)
        metadata_dir = Path(dist._path)
        site = metadata_dir.parent.resolve()
        wheel_meta = dist.read_text('WHEEL') or ''
        tags = [line[5:] for line in wheel_meta.splitlines() if line.startswith('Tag: ')]
        if not tags:
            report['errors'].append(f'No wheel tag: {name}')
            continue
        python, abi, platform = tags[0].split('-')
        if all(tag.split('-')[1:] == [abi, platform] for tag in tags):
            python = '.'.join(dict.fromkeys(tag.split('-')[0] for tag in tags))
        wheel_name = f'{name.replace("-", "_")}-{dist.version}-{python}-{abi}-{platform}.whl'
        destination = wheels / wheel_name
        if destination.is_file() and wheel_name in prior_entries:
            with destination.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != prior_entries[wheel_name]['sha256']:
                raise ValueError(f'Previously verified local wheel changed: {wheel_name}')
            report['rebuilt'].append(prior_entries[wheel_name])
            continue
        record_name = metadata_dir.name + '/RECORD'
        rows = list(csv.reader(io.StringIO(dist.read_text('RECORD') or '')))
        payload = []
        excluded = []
        for relative, expected, _ in rows:
            if relative.endswith(('.pyc', '.pyo')) or relative == record_name:
                continue
            path = Path(dist.locate_file(relative)).resolve()
            if not path.is_relative_to(site):
                excluded.append(relative)  # generated entry-point scripts, not package payload
                continue
            if not path.is_file():
                report['errors'].append(f'Missing installed file: {name}/{relative}')
                continue
            data = path.read_bytes()
            encoded = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()
            if expected and expected != 'sha256=' + encoded:
                report['errors'].append(f'Installed RECORD mismatch: {name}/{relative}')
                continue
            payload.append((path, path.relative_to(site).as_posix(), encoded, len(data)))
        if any(error.startswith(('Missing installed file: ' + name + '/', 'Installed RECORD mismatch: ' + name + '/'))
               for error in report['errors']):
            continue
        with zipfile.ZipFile(destination, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
            record = io.StringIO(newline='')
            writer = csv.writer(record)
            for path, relative, digest, length in payload:
                archive.write(path, relative)
                writer.writerow([relative, 'sha256=' + digest, length])
            writer.writerow([record_name, '', ''])
            archive.writestr(record_name, record.getvalue())
        report['rebuilt'].append({'filename': wheel_name, 'source': str(site),
                                 'sha256': hashlib.sha256(destination.read_bytes()).hexdigest(),
                                 'excluded_generated_install_files': excluded})
        print(wheel_name, flush=True)
    (work / 'REBUILT_WHEELS.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
    print(json.dumps({key: report[key] for key in ('needs_download', 'errors')}, indent=2), flush=True)


if __name__ == '__main__':
    main()
