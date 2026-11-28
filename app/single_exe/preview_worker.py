"""Private converter process. Parent contains and times out this helper."""
import sys
from pathlib import Path


def main():
    if sys.stdin.buffer.readline() != b'convert\n':
        return 2
    from app.services.document_preview_service import (
        _convert_local,
    )
    source, output = map(Path, sys.argv[-2:])
    try:
        _convert_local(source, output)
        return 0
    except Exception:
        # No source paths or document content in the caller's error response.
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
