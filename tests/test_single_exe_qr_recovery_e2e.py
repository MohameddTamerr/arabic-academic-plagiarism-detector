# -*- coding: utf-8 -*-
"""
End-to-End verification of the compiled standalone single executable:
Arabic-Plagiarism-System.exe

Tests:
1. PE Subsystem verification (IMAGE_SUBSYSTEM_WINDOWS_GUI = 2)
2. Standalone execution in isolated directory (No external Python, no repo source)
3. Waitress WSGI startup and /api/system/ping readiness
4. Health endpoint reporting Waitress production server
5. Offline QR recovery endpoints verification via HTTP against the frozen server
6. Clean shutdown
"""

import os
import sys
import time
import json
import struct
import shutil
import socket
import urllib.request
import urllib.parse
import subprocess
from pathlib import Path

EXE_PATH = Path(os.environ.get('PHASE1_TEST_EXE', r"C:\FinalUserTest\Arabic-Plagiarism-System.exe"))
if not EXE_PATH.exists():
    candidate_fresh = Path(__file__).resolve().parent.parent / "dist" / "fresh_acceptance_rc3" / "Arabic-Plagiarism-System.exe"
    if candidate_fresh.exists():
        EXE_PATH = candidate_fresh
    else:
        EXE_PATH = Path(__file__).resolve().parent.parent / "dist" / "Arabic-Plagiarism-System.exe"


def get_pe_subsystem(exe_path: Path) -> int:
    """Reads PE header subsystem field directly from binary bytes."""
    with open(exe_path, "rb") as f:
        data = f.read(1024)
        if len(data) < 64:
            return -1
        pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
        f.seek(pe_offset)
        pe_sig = f.read(4)
        if pe_sig != b"PE\x00\x00":
            return -1
        coff_header = f.read(20)
        magic = struct.unpack("<H", f.read(2))[0]
        # Standard PE32 vs PE32+ (64-bit)
        if magic == 0x20B: # PE32+
            f.seek(pe_offset + 24 + 68)
        else:
            f.seek(pe_offset + 24 + 68)
        subsystem = struct.unpack("<H", f.read(2))[0]
        return subsystem


def test_single_exe_pe_subsystem_is_windows_gui():
    """Verify IMAGE_SUBSYSTEM_WINDOWS_GUI = 2 (No CMD console window on launch)."""
    assert EXE_PATH.exists(), f"EXE not found at {EXE_PATH}"
    subsystem = get_pe_subsystem(EXE_PATH)
    assert subsystem == 2, f"Expected IMAGE_SUBSYSTEM_WINDOWS_GUI (2), got {subsystem}"


def test_single_exe_e2e_server_and_recovery_flow(tmp_path):
    """Launches compiled EXE, verifies Waitress WSGI, and performs offline account recovery via HTTP."""
    assert EXE_PATH.exists(), f"EXE not found at {EXE_PATH}"

    test_env = os.environ.copy()
    # Never bind a fixed port or touch an existing user's installation.
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    for name in ('TESTING', 'APPDATA_OVERRIDE', 'DATABASE_URL', 'DATABASE_DIR', 'CONFIG_DIR',
                 'STORAGE_ROOT', 'TEMP_UPLOAD_DIR', 'BACKUP_DIR', 'LOGS_DIR', 'PORTABLE_MODE'):
        test_env.pop(name, None)
    test_env.update(PORT=str(port), HOST='127.0.0.1', ARABIC_APP_DATA_DIR=str(tmp_path / 'data'),
                    SINGLE_EXE_WORKERS='1', SCAN_EXECUTOR_WORKERS='1', HF_HUB_OFFLINE='1')
    base = f'http://127.0.0.1:{port}'

    # Launch EXE in background
    proc = subprocess.Popen(
        [str(EXE_PATH), '--headless', f'--port={port}'],
        env=test_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    )

    server_ready = False
    start_time = time.time()
    try:
        # Wait for /api/system/ping -> 200
        while time.time() - start_time < 120:
            try:
                req = urllib.request.Request(base + "/api/system/ping")
                with urllib.request.urlopen(req, timeout=2) as resp:
                    if resp.status == 200:
                        data = json.loads(resp.read().decode("utf-8"))
                        if data.get("status") == "ok":
                            server_ready = True
                            break
            except Exception:
                time.sleep(0.5)

        assert server_ready, "Frozen executable failed to start within 120 seconds"

        # Verify /api/system/ping is 200 OK
        req_ping = urllib.request.Request(base + "/api/system/ping")
        with urllib.request.urlopen(req_ping, timeout=5) as resp:
            assert resp.status == 200
            ping_data = json.loads(resp.read().decode("utf-8"))
            assert ping_data.get("status") == "ok"

        # Test recovery routes via HTTP against the frozen server
        # 1. Decode invalid QR test (public offline endpoint)
        req_bad_qr = urllib.request.Request(
            base + "/api/recovery/decode_qr",
            data=json.dumps({"image_base64": "invalid_base64"}).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req_bad_qr, timeout=5) as resp:
                pass
        except urllib.error.HTTPError as err:
            assert err.code in (400, 422)
            err_data = json.loads(err.read().decode("utf-8"))
            assert err_data.get("success") is False

        # 2. Verify and authorize endpoint check (public offline endpoint)
        req_verify = urllib.request.Request(
            base + "/api/recovery/verify_and_authorize",
            data=json.dumps({
                "username": "non_existent_recovery_user_xyz",
                "manual_code": "01234567-89ABCDEF-01234567-89ABCDEF",
                "pin": "123456"
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req_verify, timeout=5) as resp:
                pass
        except urllib.error.HTTPError as err:
            assert err.code in (400, 404, 422)
            err_data = json.loads(err.read().decode("utf-8"))
            assert err_data.get("success") is False

    finally:
        # Only this test's process tree may be stopped (never image-wide taskkill).
        import psutil
        if proc.poll() is None:
            children = psutil.Process(proc.pid).children(recursive=True)
            for child in reversed(children):
                try:
                    child.terminate()
                except psutil.NoSuchProcess:
                    pass
            proc.terminate()
            _, alive = psutil.wait_procs(children, timeout=10)
            for child in alive:
                child.kill()
            proc.communicate(timeout=10)
