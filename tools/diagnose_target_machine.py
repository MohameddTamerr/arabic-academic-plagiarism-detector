# -*- coding: utf-8 -*-
"""
RAASID Privacy-Preserving Diagnostic Tool for Deployment Machines
أداة تشخيص الأعطال وفحص بيئة التشغيل لراصد (مع مراعاة الخصوصية المؤسسية)
"""

import os
import sys
import json
import time
import shutil
import sqlite3
import platform
from datetime import datetime
from pathlib import Path

# Force UTF-8 stdout
if sys.stdout.encoding != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Add project root to path
ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))


def get_hardware_info():
    info = {
        'platform': platform.platform(),
        'processor': platform.processor(),
        'machine': platform.machine(),
        'python_version': platform.python_version(),
        'cpu_count_logical': os.cpu_count() or 1,
    }
    try:
        import psutil
        vm = psutil.virtual_memory()
        info['ram_total_gb'] = round(vm.total / (1024**3), 2)
        info['ram_available_gb'] = round(vm.available / (1024**3), 2)
        info['ram_percent_used'] = vm.percent
        disk = psutil.disk_usage(str(ROOT_DIR))
        info['disk_total_gb'] = round(disk.total / (1024**3), 2)
        info['disk_free_gb'] = round(disk.free / (1024**3), 2)
        info['disk_percent_used'] = disk.percent
    except ImportError:
        total, used, free = shutil.disk_usage(str(ROOT_DIR))
        info['disk_free_gb'] = round(free / (1024**3), 2)
        info['ram_notice'] = 'psutil not installed; detailed RAM stats omitted.'
    return info


def check_database_integrity():
    from app.repositories import base_repo
    from app.models.schema import JobRecord, LegacyReport
    from app.models.research_schema import Research

    db_info = {'connected': False, 'integrity': 'unknown', 'tables': {}}
    try:
        with base_repo.get_session() as session:
            conn = session.connection().connection
            cursor = conn.cursor()
            cursor.execute("PRAGMA integrity_check;")
            res = cursor.fetchone()
            db_info['integrity'] = res[0] if res else 'failed'
            db_info['connected'] = True

            cursor.execute("PRAGMA foreign_key_check;")
            fk_errs = cursor.fetchall()
            db_info['foreign_key_violations'] = len(fk_errs)

            # Table row counts
            for tbl in ['research', 'research_files', 'reports', 'documents', 'segments', 'job_records', 'audit_logs']:
                try:
                    cursor.execute(f"SELECT COUNT(*) FROM {tbl};")
                    db_info['tables'][tbl] = cursor.fetchone()[0]
                except Exception as e:
                    db_info['tables'][tbl] = f"Error: {e}"

            # Job record summary
            cursor.execute("SELECT status, COUNT(*) FROM job_records GROUP BY status;")
            db_info['jobs_by_status'] = dict(cursor.fetchall())

            # Research status summary
            cursor.execute("SELECT scan_status, COUNT(*) FROM research GROUP BY scan_status;")
            db_info['research_by_scan_status'] = dict(cursor.fetchall())

    except Exception as exc:
        db_info['error'] = str(exc)

    return db_info


def check_index_cache():
    import config
    cache_info = {'exists': False, 'files': []}
    cache_dir = Path(config.STORAGE_ROOT) / 'cache'
    if cache_dir.exists():
        for p in cache_dir.glob('pipeline_index_*.pkl'):
            cache_info['files'].append({
                'name': p.name,
                'size_mb': round(p.stat().st_size / (1024 * 1024), 2),
                'modified': datetime.fromtimestamp(p.stat().st_mtime).isoformat()
            })
        cache_info['exists'] = bool(cache_info['files'])
    return cache_info


def run_full_diagnosis():
    print("=" * 65)
    print("   RAASID System Diagnostic Tool (Target Machine Verification)")
    print("   Status and Environment Assessment")
    print("=" * 65)

    timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
    report = {
        'diagnostic_timestamp': timestamp,
        'hardware': get_hardware_info(),
        'database': check_database_integrity(),
        'index_cache': check_index_cache(),
    }

    # Print summary
    hw = report['hardware']
    print(f"\n[1] Hardware & OS:")
    print(f"  - Platform: {hw.get('platform')}")
    print(f"  - CPU Cores: {hw.get('cpu_count_logical')}")
    if 'ram_total_gb' in hw:
        print(f"  - RAM: {hw.get('ram_available_gb')} GB available / {hw.get('ram_total_gb')} GB total ({hw.get('ram_percent_used')}% used)")
    print(f"  - Disk Free: {hw.get('disk_free_gb')} GB free")

    db = report['database']
    print(f"\n[2] SQLite Database:")
    print(f"  - Connected: {db.get('connected')}")
    print(f"  - PRAGMA integrity_check: {db.get('integrity')}")
    print(f"  - Foreign Key Violations: {db.get('foreign_key_violations', 0)}")
    print(f"  - Table Counts: {db.get('tables')}")
    print(f"  - Jobs by Status: {db.get('jobs_by_status')}")
    print(f"  - Research by Status: {db.get('research_by_scan_status')}")

    cache = report['index_cache']
    print(f"\n[3] Pipeline Index Cache:")
    print(f"  - Cache Exists: {cache.get('exists')}")
    for f in cache.get('files', []):
        print(f"    * {f['name']} ({f['size_mb']} MB, modified {f['modified']})")

    # Output to diagnostics directory
    diag_dir = ROOT_DIR / 'Diagnostics'
    diag_dir.mkdir(parents=True, exist_ok=True)
    out_file = diag_dir / f"raasid_target_diagnostic_{timestamp}.json"
    with open(out_file, 'w', encoding='utf-8') as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"\n[+] Diagnostic report saved to: {out_file}")
    print("=" * 65)
    return report


if __name__ == '__main__':
    run_full_diagnosis()
