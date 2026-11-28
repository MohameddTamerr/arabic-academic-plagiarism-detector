"""Capture existing package versions for an isolated Phase 1 build; no global installs."""
from importlib.metadata import distributions
from pathlib import Path
import json
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]


def main():
    output = ROOT / 'scratch' / 'phase1-dependencies'
    output.mkdir(exist_ok=True)
    selected = {}
    for search in (None, [str(ROOT / 'vendor')]):
        for dist in (distributions() if search is None else distributions(path=search)):
            name = dist.metadata.get('Name')
            if name:
                selected[canonicalize_name(name)] = dist.version
    original = dict(selected)
    # pdfplumber needs Pillow >=12.2; FastEmbed 0.8 is the smallest release
    # accepting the existing Pillow 12.3 and ONNX Runtime 1.24.4.
    selected.update({'fastembed': '0.8.0', 'arabic-camel-primitives': '1.6.0+phase1'})
    roots = ('flask werkzeug scikit-learn numpy pymupdf pdfplumber python-docx sqlalchemy '
             'bcrypt waitress pypdf reportlab psutil pywin32 argon2-cffi qrcode opencv-python-headless '
             'pillow pyjwt cryptography pytesseract fastembed onnxruntime tokenizers '
             'arabic-camel-primitives emoji pyinstaller pytest requests regex torch transformers').split()
    (output / 'installed-inventory.json').write_text(json.dumps(original, indent=2), encoding='utf-8')
    (output / 'constraints.txt').write_text(''.join(f'{n}=={v}\n' for n, v in sorted(selected.items())
                                               if n not in ('lightecc', 'pip')), encoding='utf-8')
    (output / 'requirements.in').write_text(''.join(f'{n}=={selected[n]}\n' for n in roots), encoding='utf-8')
    print(output)


if __name__ == '__main__':
    main()
