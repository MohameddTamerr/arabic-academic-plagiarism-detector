"""Release blockers: bounded converters and a recovery bypass unavailable in production."""
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import time

import psutil
import pytest

from app.services import document_preview_service as previews
from app.security import emergency_recovery
from app.utils.owned_process import run_converter


def test_timed_out_converter_closes_its_entire_owned_tree(tmp_path):
    helper = tmp_path / 'hanging_helper.py'
    pidfile = tmp_path / 'child.pid'
    helper.write_text(
        "import sys,subprocess,time\n"
        "from pathlib import Path\n"
        "assert sys.stdin.buffer.readline()==b'convert\\n'\n"
        "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(120)'])\n"
        "Path(sys.argv[1]).write_text(str(p.pid))\n"
        "time.sleep(120)\n", encoding='utf-8')
    with pytest.raises(subprocess.TimeoutExpired):
        run_converter([sys.executable, str(helper), str(pidfile)], timeout=2, cwd=tmp_path)
    assert pidfile.is_file(), 'Helper did not reach its nested child'
    pid = int(pidfile.read_text())
    deadline = time.monotonic() + 5
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(.05)
    assert not psutil.pid_exists(pid), 'Owned descendant survived conversion timeout'


def test_interrupted_preview_preserves_source_and_unrelated_cache(monkeypatch, tmp_path):
    source = tmp_path / 'original.docx'
    source.write_bytes(b'original data')
    cache = tmp_path / 'cache'
    cache.mkdir()
    keep = cache / 'existing.pdf'
    keep.write_bytes(b'keep')
    monkeypatch.setattr(previews, '_preview_cache_dir', lambda: cache)
    from app.utils import owned_process
    def interrupted(command, **kwargs):
        Path(command[-1]).write_bytes(b'partial')
        raise subprocess.TimeoutExpired(command, 1)
    monkeypatch.setattr(owned_process, 'run_converter', interrupted)
    with pytest.raises(previews.DocumentPreviewError, match='timed out'):
        previews.ensure_pdf_preview(source)
    assert source.read_bytes() == b'original data'
    assert list(cache.iterdir()) == [keep]


@pytest.mark.parametrize('frozen,testing', [(True, '1'), (True, '0'), (False, '0')])
def test_emergency_bypass_does_not_authorize_production(monkeypatch, tmp_path, frozen, testing):
    monkeypatch.setattr(sys, 'frozen', frozen, raising=False)
    monkeypatch.setenv('TESTING', testing)
    monkeypatch.setattr(emergency_recovery, 'is_windows_admin', lambda: False)
    database = tmp_path / 'must-not-open.db'
    ok, _, _, code = emergency_recovery.perform_emergency_admin_reset(
        db_path=database, new_password='ReleaseTest!Secure2026', confirmed=True,
        interactive=False, bypass_elevation_for_test=True)
    assert not ok and code == 'ACCESS_DENIED'
    assert not database.exists()


def test_release_entrypoint_does_not_expose_recovery_bypass_or_lan_default():
    text = (Path(__file__).resolve().parents[1] / 'app/single_exe/entrypoint.py').read_text(encoding='utf-8')
    assert "'--bypass-elevation-for-test'" not in text
    assert "os.environ.get('HOST', '127.0.0.1')" in text
    assert 'candidate_dbs = [data_db] if data_db.exists() else []' in text


def test_gui_recovery_without_console_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, 'stdin', None)
    monkeypatch.setattr(emergency_recovery, 'is_windows_admin', lambda: True)
    assert emergency_recovery.check_local_confirmation(False, True) is False
    ok, _, _, code = emergency_recovery.perform_emergency_admin_reset(
        db_path=tmp_path / 'must-not-open.db', confirmed=True, interactive=True)
    assert not ok and code == 'PASSWORD_REQUIRED'


@pytest.mark.parametrize('target,expected', [('missing_account', 'USER_NOT_FOUND'), ('employee', 'NOT_ADMIN')])
def test_emergency_recovery_never_falls_back_to_another_account(monkeypatch, tmp_path, target, expected):
    database = tmp_path / 'isolated.db'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE users(id INTEGER PRIMARY KEY, username TEXT, full_name TEXT, role TEXT, session_version INTEGER)')
        db.executemany('INSERT INTO users VALUES(?,?,?,?,?)',
                       [(1, 'admin', 'Original admin', 'system_admin', 1),
                        (2, 'employee', 'Original employee', 'employee', 1)])
    before = database.read_bytes()
    monkeypatch.setattr(emergency_recovery, 'is_windows_admin', lambda: True)
    ok, _, _, code = emergency_recovery.perform_emergency_admin_reset(
        db_path=database, target_user=target, new_password='IsolatedReset#Secure2026!',
        confirmed=True, interactive=False)
    assert not ok and code == expected
    assert database.read_bytes() == before
