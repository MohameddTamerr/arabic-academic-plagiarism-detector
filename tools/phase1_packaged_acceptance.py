"""Exercise a candidate EXE using generated fixtures and NEW isolated data roots.

Development-host evidence only; not physical 8 GB or institutional corpus acceptance.
Use --gui to verify graceful stop through the existing administration panel.
"""

import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import sqlite3
import subprocess
import threading
import time
import traceback
import zipfile

from docx import Document
import psutil
import pymupdf
import requests


PASSAGE = ('قضت محكمة الاستئناف بتطبيق قانون الإجراءات على دعوى التعويض بعد التحقق من أدلة الجريمة. '
           'حدد المشرع حقوق المتقاضين ونطاق السلطة القضائية في مراجعة عقد التسوية الجنائي.')


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def write_json(path, value):
    with path.open('x', encoding='utf-8') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)


def port():
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        return listener.getsockname()[1]


def wait_for(action, timeout, message):
    expires = time.monotonic() + timeout
    while time.monotonic() < expires:
        value = action()
        if value:
            return value
        time.sleep(0.2)
    raise TimeoutError(message)


def make_fixtures(root):
    root.mkdir()
    fonts = pymupdf.Archive(Path(os.environ['SystemRoot']) / 'Fonts')
    css = '@font-face {font-family: Fixture; src:url(arial.ttf);} div {font-family: Fixture;}'
    for filename, heading in (('reference.pdf', 'مرجع اختبار محلي'), ('submission.pdf', 'بحث للتحكيم'),
                              ('chapter.pdf', 'الفصل الأول'), ('browser.pdf', 'اختبار واجهة المتصفح'),
                              ('private-batch.pdf', 'اختبار سرية الدفعة')):
        with pymupdf.open() as pdf:
            page = pdf.new_page()
            page.insert_htmlbox(pymupdf.Rect(40, 40, 550, 780),
                                f'<div dir="rtl"><h1>{heading}</h1><p>{PASSAGE}</p><p>{PASSAGE}</p></div>',
                                css=css, archive=fonts)
            pdf.save(root / filename)
    document = Document()
    document.add_paragraph(PASSAGE)
    document.add_paragraph('يتناول الفصل الثاني استقلال القضاء وتوثيق الاستنتاجات بالأدلة العلمية.')
    document.save(root / 'chapter.docx')
    with pymupdf.open(root / 'reference.pdf') as pdf, pymupdf.open() as raster:
        source = pdf[0]
        page = raster.new_page(width=source.rect.width, height=source.rect.height)
        page.insert_image(page.rect, pixmap=source.get_pixmap(matrix=pymupdf.Matrix(2, 2)))
        raster.save(root / 'ocr.pdf')


class Client:
    def __init__(self, base):
        self.base = base
        self.session = requests.Session()
        self.session.trust_env = False

    def call(self, method, route, expected=(200,), **kwargs):
        response = self.session.request(method, self.base + route, timeout=180, **kwargs)
        if response.status_code not in expected:
            code = ''
            if 'application/json' in response.headers.get('Content-Type', ''):
                body = response.json()
                code = body.get('code') or body.get('error_code') or body.get('error')
            raise RuntimeError(f'{method} {route}: HTTP {response.status_code}, expected {expected}: {code}')
        return response

    def login(self, username, password):
        result = self.call('POST', '/api/auth/login', json={'username': username, 'password': password}).json()
        self.session.headers['X-CSRF-Token'] = result['csrf_token']
        return result

    def admin_setup(self, username, password):
        setup = self.call('POST', '/api/auth/setup_admin', json={'username': username, 'password': password,
                                                       'full_name': 'Trial Administrator', 'recovery_pin': '846213'}).json()
        self.recovery_card = setup['recovery_card']
        self.login(username, password)
        return self

    def storage_state(self):
        return {'cookies': [{'name': cookie.name, 'value': cookie.value, 'domain': cookie.domain,
                            'path': cookie.path, 'secure': cookie.secure, 'httpOnly': True,
                            'sameSite': 'Lax', 'expires': cookie.expires or -1}
                           for cookie in self.session.cookies], 'origins': []}


class App:
    def __init__(self, exe, directory, gui, metrics, clean=True):
        self.exe = exe
        self.directory = directory
        self.gui = gui
        self.metrics = metrics
        if clean:
            directory.mkdir(exist_ok=False)
            (directory / 'Config').mkdir()
            write_json(directory / 'Config' / 'academic_settings.json', {'enable_experimental_ai_writing_analysis': True})
        self.port = port()
        self.base = f'http://127.0.0.1:{self.port}'
        self.process = None
        self.stop_monitor = threading.Event()
        self.monitor = None

    def launch(self):
        env = {key: val for key, val in os.environ.items() if key not in (
            'TESTING', 'PYTHONPATH', 'DATABASE_URL', 'APPDATA_OVERRIDE', 'DB_BACKEND', 'DATABASE_BACKEND',
            'DATABASE_DIR', 'CONFIG_DIR', 'STORAGE_ROOT', 'TEMP_UPLOAD_DIR', 'BACKUP_DIR', 'LOGS_DIR', 'DIAGNOSTICS_DIR',
        )}
        windows = Path(os.environ['SystemRoot'])
        env.update(ARABIC_APP_DATA_DIR=str(self.directory), HOST='127.0.0.1', SINGLE_EXE_WORKERS='1',
                   MAX_CONCURRENT_SCANS='1', SCAN_EXECUTOR_WORKERS='1', MAX_CONCURRENT_INDEX_BUILDS='1',
                   MAX_CONCURRENT_OCR_JOBS='1', PDF_OCR_WORKERS='1', OMP_NUM_THREADS='2', MKL_NUM_THREADS='2',
                   OPENBLAS_NUM_THREADS='2', HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1',
                   HF_HUB_DISABLE_TELEMETRY='1', HTTP_PROXY='http://127.0.0.1:1', HTTPS_PROXY='http://127.0.0.1:1',
                   ALL_PROXY='http://127.0.0.1:1', NO_PROXY='127.0.0.1,localhost,::1',
                   PATH=os.pathsep.join((str(self.exe.parent / 'OCR_Runtime'), str(windows / 'System32'), str(windows))))
        args = [str(self.exe), f'--port={self.port}']
        if self.gui:
            args.append('--show-console')
        else:
            args.append('--headless')
        start = time.perf_counter()
        self.process = subprocess.Popen(args, env=env, cwd=self.directory, creationflags=subprocess.CREATE_NO_WINDOW)
        self.monitor = threading.Thread(target=self.sample, daemon=True)
        self.monitor.start()
        client = Client(self.base)

        def ready():
            if self.process.poll() is not None:
                raise RuntimeError(f'Executable exited before readiness ({self.process.returncode})')
            try:
                return client.session.get(self.base + '/api/system/ping', timeout=0.6).ok
            except requests.RequestException:
                return False

        wait_for(ready, 150, 'Waitress readiness')
        self.metrics['startup_seconds'] = time.perf_counter() - start
        return self

    def sample(self):
        root = psutil.Process(self.process.pid)
        peers = set()
        next_net = 0
        self.metrics.update(max_tree_rss=0, max_tree_private=0, min_available=psutil.virtual_memory().available,
                            non_loopback=0, samples=0)
        while not self.stop_monitor.is_set():
            if self.process.poll() is not None:
                return
            rss = private = 0
            now = time.monotonic()
            try:
                children = root.children(recursive=True)
            except psutil.NoSuchProcess:
                return
            for child in [root, *children]:
                try:
                    info = child.memory_info()
                    rss += info.rss
                    private += info.private
                    if now >= next_net:
                        for conn in child.net_connections('inet'):
                            if conn.raddr and not ipaddress.ip_address(conn.raddr.ip).is_loopback:
                                peers.add(conn.raddr.ip)
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
            if now >= next_net:
                next_net = now + 0.5
            self.metrics['max_tree_rss'] = max(self.metrics['max_tree_rss'], rss)
            self.metrics['max_tree_private'] = max(self.metrics['max_tree_private'], private)
            self.metrics['min_available'] = min(self.metrics['min_available'], psutil.virtual_memory().available)
            self.metrics['non_loopback'] = len(peers)
            self.metrics['samples'] += 1
            self.stop_monitor.wait(0.05)

    def wait_clean_close(self, evidence_dir, stage):
        workers = [process for process in psutil.Process(self.process.pid).children(recursive=True)
                   if process.name().casefold() == self.exe.name.casefold()]
        write_json(evidence_dir / f'{stage}-stop-ready.json', {'pid': self.process.pid, 'port': self.port})
        started = time.perf_counter()
        assert self.process.wait(timeout=900) == 0, 'Launcher exited unsuccessfully'
        assert not (self.directory / 'Config' / 'system.pid').exists(), 'PID file remains'
        assert not (self.directory / 'Config' / 'system.lock').exists(), 'instance lock remains'
        with (self.directory / 'Logs' / 'application.log').open(encoding='utf-8') as log:
            events = [json.loads(line) for line in log if 'Stopping system gracefully...' in line or 'System stopped cleanly.' in line]
        assert events[-1]['message'] == 'System stopped cleanly.'
        assert events[-2]['message'] == 'Stopping system gracefully...'
        self.metrics['shutdown_log_seconds'] = (datetime.fromisoformat(events[-1]['timestamp']) -
                                                datetime.fromisoformat(events[-2]['timestamp'])).total_seconds()
        with socket.socket() as probe:
            probe.settimeout(0.5)
            assert probe.connect_ex(('127.0.0.1', self.port)) != 0, 'Listener remains bound'
        self.metrics['graceful_close'] = True
        self.metrics['operator_wait_and_shutdown_seconds'] = time.perf_counter() - started
        _, running = psutil.wait_procs(workers, timeout=5)
        assert not running, 'Frozen worker or launcher process remains'
        self.metrics['frozen_children_exited'] = len(workers)
        assert integrity(self.directory) == 'ok'
        self.stop_monitor.set()
        self.monitor.join(timeout=3)

    def cleanup_failed_trial(self):
        self.stop_monitor.set()
        if self.monitor is not None:
            self.monitor.join(timeout=3)
        if self.process is None or self.process.poll() is not None:
            return
        children = psutil.Process(self.process.pid).children(recursive=True)
        for child in reversed(children):
            try:
                child.terminate()
            except psutil.NoSuchProcess:
                pass
        self.process.terminate()
        _, alive = psutil.wait_procs(children, timeout=10)
        self.process.wait(timeout=10)
        self.metrics['forced_test_cleanup'] = not alive


def integrity(data_dir):
    database = data_dir / 'Database' / 'papers.db'
    with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as connection:
        return connection.execute('PRAGMA integrity_check').fetchone()[0]


def check_ai(report, legacy):
    ai = report['ai_analysis']
    assert report['plagiarism_analysis']['status'] == 'completed'
    assert ai['status'] == 'unavailable' and ai['reason'] == 'no_validated_model', ai['reason']
    assert ai['validation_status'] == 'no_validated_model'
    assert ai['model'] is None and ai['paragraphs'] == []
    for name in ('estimated_ai_percentage', 'estimated_human_percentage', 'uncertain_percentage', 'unanalyzed_percentage'):
        assert ai[name] is None


def scan(client, fixture, *, mode='fast', allow_rescan=False):
    start = time.perf_counter()
    with fixture.open('rb') as original:
        pending = client.call('POST', '/api/scan', files={'file': (fixture.name, original)},
                              data={'title': fixture.stem, 'author': 'Acceptance author', 'ocr_mode': mode,
                                    'allow_rescan': '1' if allow_rescan else '0'}).json()
    result = completed(client, pending['task_id'])
    return result, time.perf_counter() - start, pending['task_id']


def completed(client, task_id):
    def read():
        body = client.call('GET', '/api/tasks/' + task_id).json()
        if body['status'] in ('error', 'failed', 'cancelled', 'interrupted'):
            raise RuntimeError(f'Analysis failed: {body.get("error")}')
        return body.get('result') if body['status'] == 'completed' else None

    return wait_for(read, 600, 'Scan completion')


def person(admin, username, role, department):
    initial_password = 'F!a9' + secrets.token_urlsafe(17)
    admin.call('POST', '/api/admin/users', expected=(201,), json=dict(username=username, password=initial_password,
               full_name='Trial ' + role, role=role, department=department))
    client = Client(admin.base)
    client.login(username, initial_password)
    if role == 'employee':
        password = 'F!b9' + secrets.token_urlsafe(17)
        client.call('POST', '/api/auth/complete_first_login', json={'new_password': password,
                    'confirm_password': password, 'recovery_pin': '846215'})
        client.call('POST', '/api/auth/acknowledge_recovery_card', json={'acknowledged': True})
        client.login(username, password)
    return client


def run(exe, root, gui, legacy, browser):
    root.mkdir(exist_ok=False)
    fixtures = root / 'fixtures'
    make_fixtures(fixtures)
    results = {'exe_sha256': sha256(exe), 'host_ram': psutil.virtual_memory().total, 'cases': {},
               'runs': {}, 'errors': [], 'ui': {}, 'legacy_preflight': legacy}
    records = results['cases']
    app = None
    username, password = 'acceptance_admin', 'F!c9' + secrets.token_urlsafe(23)
    try:
        app = App(exe, root / 'fresh', gui, results['runs'].setdefault('fresh', {})).launch()
        admin = Client(app.base).admin_setup(username, password)
        # Only this NEW trial administrator is recovered; no installed user's credentials.
        recovery = Client(app.base)
        card = admin.recovery_card
        assert recovery.call('POST', '/api/recovery/decode_qr',
                             json={'image_data': card['qr_image_data_url']}).json()['success']
        authorization = {'username': username, 'manual_code': card['manual_recovery_code'], 'pin': '846213'}
        recovery.call('POST', '/api/recovery/verify_and_authorize', expected=(400,),
                      json={**authorization, 'pin': '000000'})
        token = recovery.call('POST', '/api/recovery/verify_and_authorize', json=authorization).json()['reset_token']
        replacement_password = 'F!e9' + secrets.token_urlsafe(23)
        reset = {'reset_token': token, 'new_password': replacement_password,
                 'confirm_password': replacement_password, 'pin': '846219'}
        replacement = recovery.call('POST', '/api/recovery/complete_reset', json=reset).json()['replacement_card']
        assert replacement['manual_recovery_code'] != card['manual_recovery_code']
        admin.call('GET', '/api/admin/users', expected=(401,))
        recovery.call('POST', '/api/recovery/complete_reset', expected=(400,), json=reset)
        recovery.call('POST', '/api/recovery/verify_and_authorize', expected=(400,), json=authorization)
        recovery.call('POST', '/api/auth/login', expected=(401,), json={'username': username, 'password': password})
        password = replacement_password
        admin = Client(app.base)
        admin.login(username, password)
        records['offline_recovery'] = {'qr_decode': True, 'pin_required': True,
            'old_session_revoked': True, 'token_single_use': True, 'old_card_revoked': True,
            'replacement_login': True, 'isolated_test_account_only': True}
        anonymous = Client(app.base)
        records['anonymous_admin_users'] = anonymous.call('GET', '/api/admin/users', expected=(401,)).status_code
        employee = person(admin, 'trial_employee', 'employee', 'قانون وفقه')
        outside = person(admin, 'outside_employee', 'employee', 'طب وعلوم صحية')
        reviewer = person(admin, 'trial_reviewer', 'reviewer', 'قانون وفقه')
        records['employee_admin_users'] = employee.call('GET', '/api/admin/users', expected=(403,)).status_code
        started = time.perf_counter()
        with (fixtures / 'reference.pdf').open('rb') as file:
            ref = admin.call('POST', '/api/papers', files={'file': ('reference.pdf', file)},
                             data={'title': 'Acceptance reference', 'author': 'Fixture', 'category': 'قانون وفقه'}).json()
        records['reference_index_seconds'] = time.perf_counter() - started

        raw_hashes = {}
        for name, actor in (('submission.pdf', employee), ('chapter.docx', admin), ('ocr.pdf', admin)):
            report, elapsed, task_id = scan(actor, fixtures / name)
            check_ai(report, legacy)
            report_id = report['id']
            case = {'id': report_id, 'seconds': elapsed, 'words': report['total_words'],
                    'overall_pct': report['overall_pct'], 'ai': report['ai_analysis']['validation_status']}
            records[name] = case
            assert report['total_words'] > 0 and report['overall_pct'] > 0
            raw_hashes[report_id] = sha256(fixtures / name)
            pdf_info = actor.call('GET', f'/api/pdf/report/{report_id}/info').json()
            case['preview_pages'] = pdf_info['page_count']
            if name == 'submission.pdf':
                submitted_id = report_id
                evidence = actor.call('GET', f'/api/reports/{report_id}/evidence').json()
                case['evidence'] = evidence['total_items']
                assert case['evidence'] > 0, 'No plagiarism evidence returned'
                assert any(row.get('source_id') == ref.get('id') for row in report['sources']), 'Seeded reference missing'
                highlights = actor.call('GET', f'/api/pdf/report/{report_id}/highlights?page=1').json()['highlights']
                case['highlights'] = len(highlights)
                assert highlights, 'Known matched passage has zero PDF highlights'
                for item in highlights:
                    x0, y0, x1, y1 = item['rect']
                    assert 0 <= x0 < x1 <= item['page_width'] and 0 <= y0 < y1 <= item['page_height'], 'Highlight outside page'
                case['outside_report_get'] = outside.call('GET', f'/api/reports/{report_id}', expected=(403,)).status_code
                if not legacy:
                    case['outside_task_get'] = outside.call('GET', f'/api/tasks/{task_id}', expected=(403,)).status_code
                    for endpoint in ('submit_to_admin', 'upload_latest_pdf'):
                        case['outside_' + endpoint] = outside.call('POST', f'/api/reports/{report_id}/{endpoint}', expected=(403,)).status_code

        warm, seconds, _ = scan(admin, fixtures / 'submission.pdf', allow_rescan=True)
        check_ai(warm, legacy)
        raw_hashes[warm['id']] = sha256(fixtures / 'submission.pdf')
        records['warm_scan_seconds'] = seconds

        start = time.perf_counter()
        sections = ('chapter.pdf', 'chapter.docx')
        files = [('files[]', (name, (fixtures / name).read_bytes())) for name in sections]
        thesis_actor = admin if legacy else employee
        pending = thesis_actor.call('POST', '/api/batch/thesis', expected=(202,), files=files,
                             data=[('title', 'Acceptance thesis'), ('author', 'Fixture researcher'),
                                   ('orders[]', '0'), ('orders[]', '1'), ('ocr_mode', 'fast')]).json()
        if not legacy:
            task_route = f"/api/tasks/{pending['task_id']}"
            status_before_scope_check = employee.call('GET', task_route).json()['status']
            assert status_before_scope_check in ('queued', 'running')
            thesis_route = f"/api/thesis/{pending['research_id']}/status"
            employee.call('GET', thesis_route)
            records['department_scope'] = {'live_status': status_before_scope_check,
                'outside_live_task': outside.call('GET', task_route, expected=(403,)).status_code,
                'outside_thesis': outside.call('GET', thesis_route, expected=(403,)).status_code}
        thesis = completed(thesis_actor, pending['task_id'])
        check_ai(thesis, legacy)
        assert thesis['file_count'] == 2 and thesis['file_names'] == list(sections), 'Merged thesis files or order differ'
        assert {s['file_index'] for s in thesis['segments']} == {0, 1}
        assert all(admin.call('GET', f"/api/pdf/report/{thesis['id']}/info?file_index={index}").json()['page_count']
                   for index in range(2))
        records['thesis'] = {'id': thesis['id'], 'files': thesis['file_count'], 'file_indices': [0, 1],
                             'seconds': time.perf_counter() - start}

        review = f'/api/reports/{submitted_id}'
        records['review'] = {}
        records['review']['employee_preliminary'] = employee.call('POST', review + '/initial_accept', expected=(403,)).status_code
        employee.call('POST', review + '/submit_to_admin', json={'notes': 'Acceptance fixture'})
        if not legacy:
            assert employee.call('GET', review).json()['submitted_by'] == 'trial_employee'
        records['review']['reviewer_preliminary'] = reviewer.call('POST', review + '/initial_accept').status_code
        records['review']['reviewer_final'] = reviewer.call('POST', review + '/final_accept', expected=(403,)).status_code
        final = admin.call('POST', review + '/final_accept').json()
        assert final['review_status'] == 'final_accepted'
        records['review']['admin_final'] = final['review_status']
        records['review']['certificate'] = admin.call('GET', final['certificate_url']).status_code
        if not legacy:
            records['review']['final_resubmit'] = employee.call('POST', review + '/submit_to_admin', expected=(409,)).status_code
            records['review']['final_replace'] = employee.call('POST', review + '/upload_latest_pdf', expected=(409,)).status_code
            private_label = 'private-release-trial'
            with (fixtures / 'private-batch.pdf').open('rb') as batch_file:
                private = employee.call('POST', '/api/batch/independent', expected=(202,),
                    files={'files[]': ('private-batch.pdf', batch_file)},
                    data={'titles[]': private_label, 'authors[]': 'Scope fixture', 'label': private_label,
                          'ocr_mode': 'fast'}).json()
            batch_url = f"/api/batch/{private['batch_id']}"
            item_id = employee.call('GET', batch_url).json()['items'][0]['research_id']
            scope = records['department_scope']
            scope['outside_batch'] = outside.call('GET', batch_url, expected=(403,)).status_code
            scope['outside_batch_retry'] = outside.call('POST', f'{batch_url}/item/{item_id}/retry', expected=(403,)).status_code
            for route, query in (('batches', private_label), ('researches', private_label)):
                listing = f'/api/{route}?q={query}'
                assert employee.call('GET', listing).json()[route]
                assert not outside.call('GET', listing).json()[route]
            scope['outside_lists_empty'] = True

            def batch_finished():
                payload = employee.call('GET', batch_url).json()
                if payload['status'] in ('partial', 'error'):
                    raise RuntimeError('Scope batch failed to analyze')
                return payload['status'] == 'completed'

            wait_for(batch_finished, 60, 'authorized batch completion')
            check_ai(employee.call('GET', f'{batch_url}/item/{item_id}/report').json(), legacy)
            scope['outside_batch_report'] = outside.call('GET', f'{batch_url}/item/{item_id}/report', expected=(403,)).status_code

        if browser:
            write_json(root / 'browser-session.json', admin.storage_state())
            write_json(root / 'browser-ready.json', {'base': app.base, 'report_id': submitted_id})
            done = root / 'browser-done.json'
            wait_for(done.is_file, 900, 'browser acceptance handoff')
            results['ui'] = json.loads(done.read_bytes())
            assert not results['ui'].get('error'), results['ui']
            assert all(results['ui'].get(name) is True for name in (
                'single_primary_action', 'fast_ocr', 'ai_unavailable_visible',
                'source_and_evidence_tabs', 'pdf_page_loaded'))

        started = time.perf_counter()
        backup = admin.call('POST', '/api/admin/backup', json={'label': 'Isolated acceptance'}).json()
        backup_id = backup['backup_id']
        archive = Path(backup['backup']['file_path']).resolve()
        assert archive.is_relative_to(app.directory / 'Backups')
        with zipfile.ZipFile(archive) as package:
            assert not package.testzip()
            manifest = json.loads(package.read('manifest.json'))
            files = next(entry for entry in manifest['components'] if entry['name'] == 'persistent_files')
            hashes = {ref['sha256'] for ref in files['files']}
        assert set(raw_hashes.values()) | {sha256(fixtures / 'chapter.pdf')} <= hashes
        validated = admin.call('POST', f'/api/admin/backups/{backup_id}/validate').json()
        assert validated['validation']['valid']
        records['backup'] = {'seconds_including_validation': time.perf_counter() - started, 'hashes': len(hashes),
                             'bytes': archive.stat().st_size, 'sha256': sha256(archive)}

        if gui:
            app.wait_clean_close(root, 'fresh')
            drain_receipt = root / 'fresh-drain.json'
            if drain_receipt.is_file():
                drain = json.loads(drain_receipt.read_bytes())
                database = app.directory / 'Database' / 'papers.db'
                with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as conn:
                    state, result = conn.execute('SELECT status, result_json FROM scan_jobs WHERE id = ?',
                                                 (drain['task_id'],)).fetchone()
                assert drain['status_before_stop'] == 'running' and state == 'completed'
                check_ai(json.loads(result), legacy)
                records['active_shutdown_scan'] = {'status_before_stop': drain['status_before_stop'], 'persisted_status': state}
        else:
            app.cleanup_failed_trial()
        app = App(exe, root / 'restore', gui, results['runs'].setdefault('restore', {})).launch()
        destination = Client(app.base).admin_setup('restore_admin', 'F!d9' + secrets.token_urlsafe(23))
        copied = app.directory / 'Backups' / archive.name
        shutil.copy2(archive, copied)
        assert sha256(copied) == records['backup']['sha256']
        start = time.perf_counter()
        assert destination.call('POST', f'/api/admin/backups/{backup_id}/restore', json={'confirmation': backup_id}).json()['success']
        destination = Client(app.base)
        destination.login(username, password)
        for identifier, digest in raw_hashes.items():
            report = destination.call('GET', f'/api/reports/{identifier}').json()
            restored_path = Path(report['file_path']).resolve()
            assert restored_path.is_relative_to(app.directory / 'Storage') and sha256(restored_path) == digest
            assert destination.call('GET', f'/api/pdf/report/{identifier}/info').json()['page_count']
            check_ai(report, legacy)
        for index in range(2):
            destination.call('GET', f"/api/pdf/report/{thesis['id']}/info?file_index={index}")
        database = app.directory / 'Database' / 'papers.db'
        with closing(sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)) as conn:
            thesis_sources = conn.execute('SELECT original_filename, file_path FROM research_files WHERE research_id=? '
                                          'ORDER BY file_order', (thesis['research_id'],)).fetchall()
        assert [name for name, _ in thesis_sources] == list(sections)
        for name, path in thesis_sources:
            restored_path = Path(path).resolve()
            assert restored_path.is_relative_to(app.directory / 'Storage')
            assert sha256(restored_path) == sha256(fixtures / name)
        records['restore'] = {'seconds_including_verification': time.perf_counter() - start,
                              'verified_report_originals': len(raw_hashes), 'verified_thesis_previews': 2,
                              'verified_thesis_originals': len(thesis_sources),
                              'sqlite_integrity': integrity(app.directory)}
        assert records['restore']['sqlite_integrity'] == 'ok'
        if gui:
            app.wait_clean_close(root, 'restore')
        else:
            app.cleanup_failed_trial()

        app = App(exe, root / 'restore', gui, results['runs'].setdefault('restart', {}), clean=False).launch()
        restarted = Client(app.base)
        restarted.login(username, password)
        for identifier in [*raw_hashes, thesis['id']]:
            check_ai(restarted.call('GET', f'/api/reports/{identifier}/summary').json(), legacy)
        records['restart_reopened'] = len(raw_hashes) + 1
        benchmark_request = root.with_name(root.name + '-benchmark.json')
        if benchmark_request.is_file():
            benchmark = json.loads(benchmark_request.read_bytes())
            source = Path(benchmark['source']).resolve(strict=True)
            name = fixtures / 'academic-24-page-excerpt.pdf'
            with pymupdf.open(source) as original, pymupdf.open() as excerpt:
                excerpt.insert_pdf(original, from_page=0, to_page=23)
                excerpt.save(name, garbage=3, deflate=True)
                assert len(excerpt) == 24
            details = {'pages': 24, 'input_sha256': sha256(name), 'seconds': [], 'words': None, 'errors': []}
            records['academic_excerpt'] = details
            for repeat in range(2):
                try:
                    classified, elapsed, _ = scan(restarted, name, mode='fast', allow_rescan=bool(repeat))
                    check_ai(classified, legacy)
                    details['words'] = classified['total_words']
                    details['seconds'].append(elapsed)
                except Exception as exc:
                    details['errors'].append(f'{type(exc).__name__}: {exc}')
                    break
        if gui:
            app.wait_clean_close(root, 'restart')
        else:
            app.cleanup_failed_trial()
        app = None
        assert all(run.get('non_loopback') == 0 for run in results['runs'].values())
    except Exception as exc:
        results['errors'].append(f'{type(exc).__name__}: {exc}')
        results['error_trace'] = [f'{frame.name}:{frame.lineno}' for frame in traceback.extract_tb(exc.__traceback__)]
    finally:
        if app:
            app.cleanup_failed_trial()
        write_json(root / 'results.json', results)
        print(json.dumps(results, ensure_ascii=False), flush=True)
    return 1 if results['errors'] else 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--gui', action='store_true')
    parser.add_argument('--browser', action='store_true')
    parser.add_argument('--legacy', action='store_true')
    options = parser.parse_args()
    raise SystemExit(run(options.exe.resolve(), options.output.resolve(), options.gui, options.legacy, options.browser))
