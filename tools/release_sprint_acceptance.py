"""Current-artifact release sprint checks, extending the supported Phase 1 drill.

All input documents/accounts/data roots are disposable generated fixtures. This
script never points at an installed user's database. Graceful stops use the
existing administration-panel UI; no security/AV check is bypassed.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import time

from tools import phase1_packaged_acceptance as qa

EXTRA = {'sse': [], 'mixed_content': {}, 'failed_jobs': [], 'recovery': {}, 'ocr_modes': {}}
APPS = {}
ADMINS = {}
original_scan = qa.scan
original_login = qa.Client.login
original_make = qa.make_fixtures


def login(self, username, password):
    result = original_login(self, username, password)
    if username in ('acceptance_admin', 'restore_admin'):
        ADMINS[self.base] = self
        app = APPS.get(self.base)
        if app is not None and not app.clean and EXTRA['recovery'].get('job_id'):
            state = self.call('GET', '/api/tasks/' + EXTRA['recovery']['job_id']).json()
            assert state['status'] == 'interrupted' and state.get('result') is None
            EXTRA['recovery']['api_interrupted_after_restart'] = True
            old = EXTRA['sse'][0]
            before = job_count(self)
            replay = self.call('GET', f"/api/tasks/{old['job_id']}/events").text
            messages = [json.loads(line[6:]) for line in replay.splitlines() if line.startswith('data: ')]
            assert messages[-1]['type'] == 'analysis_completed'
            assert sum(event['type'] == 'paragraph_result' for event in messages) == old['validated_paragraphs']
            assert job_count(self) == before
            EXTRA['recovery']['restored_sse_replay_after_restart'] = True
    return result


def make_fixtures(root):
    original_make(root)
    fonts = qa.pymupdf.Archive(Path(qa.os.environ['SystemRoot']) / 'Fonts')
    with qa.pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_htmlbox(qa.pymupdf.Rect(40, 40, 550, 780),
            '<div dir="rtl">' + qa.PASSAGE + '</div><p dir="ltr">' +
            'Academic research evaluates evidence and independent methods for sustainable development.</p>',
            css='@font-face {font-family: Fixture; src:url(arial.ttf);} * {font-family: Fixture;}', archive=fonts)
        pdf.save(root / 'mixed.pdf')


def job_count(client):
    with closing(sqlite3.connect((APPS[client.base].directory / 'Database/papers.db').as_uri() + '?mode=ro', uri=True)) as db:
        return db.execute('SELECT COUNT(*) FROM job_records').fetchone()[0]


def streamed_scan(client, fixture, *, mode='fast', allow_rescan=False):
    started = time.perf_counter()
    with fixture.open('rb') as document:
        pending = client.call('POST', '/api/scan', files={'file': (fixture.name, document)},
            data={'title': fixture.stem, 'author': 'Acceptance author', 'ocr_mode': mode,
                  'allow_rescan': '1' if allow_rescan else '0', 'enable_ai_research': '1'}).json()
    job_id = pending['task_id']
    count_before = job_count(client)
    cursor = '0:0'
    seen = {}
    attempt = None
    polls = 0
    progress = []
    terminal = None
    deadline = time.monotonic() + 280
    while time.monotonic() < deadline:
        response = client.call('GET', f'/api/tasks/{job_id}/events', headers={'Last-Event-ID': cursor})
        assert response.headers['Content-Type'].startswith('text/event-stream')
        polls += 1
        for line in response.text.splitlines():
            if line.startswith('id: '):
                cursor = line[4:]
            elif line.startswith('data: '):
                event = json.loads(line[6:])
                if event['type'] == 'job_started':
                    if attempt != event['attempt']:
                        attempt = event['attempt']
                        seen.clear()
                elif event['type'] == 'paragraph_result':
                    number = event['paragraph_id']
                    assert number not in seen, 'Duplicate paragraph on reconnect'
                    assert event['status'] == 'completed'
                    seen[number] = event
                elif event['type'] == 'progress':
                    if event.get('percentage') is not None:
                        assert event['total'] > 0
                        assert abs(event['percentage'] - 100 * event['completed'] / event['total']) < .011
                    progress.append(event.get('stage'))
                elif event['type'].startswith('analysis_'):
                    terminal = event['type']
        if terminal:
            break
        time.sleep(.25)
    assert terminal == 'analysis_completed', terminal
    report = qa.completed(client, job_id)
    assert len(seen) == len(report['segments'])
    for number, segment in enumerate(report['segments'], 1):
        assert seen[number]['similarity_score'] == segment['score']
        assert seen[number]['classification'] == segment['status']
    denominator = max(1, report['coverage_denominator_tokens'])
    assert report['overall_pct'] == min(round(100 * report['coverage_numerator_tokens'] / denominator, 1), 100)
    # A terminal reconnect returns state but never duplicates paragraphs or jobs.
    replay = client.call('GET', f'/api/tasks/{job_id}/events', headers={'Last-Event-ID': cursor})
    assert 'paragraph_result' not in replay.text
    assert 'analysis_completed' in replay.text
    assert job_count(client) == count_before
    qa.check_ai(report, False)
    primary_elapsed = time.perf_counter() - started
    root_process = qa.psutil.Process(APPS[client.base].process.pid)
    rss_after = 0
    for process in [root_process, *root_process.children(recursive=True)]:
        try:
            rss_after += process.memory_info().rss
        except qa.psutil.NoSuchProcess:
            pass
    EXTRA['sse'].append({'fixture': fixture.name, 'mode': mode, 'seconds': primary_elapsed, 'tree_rss_after': rss_after, 'job_id': job_id, 'connections': polls + 1,
                         'validated_paragraphs': len(seen), 'stages_observed': sorted(set(progress)),
                         'duplicate_paragraphs': 0, 'new_jobs_on_reconnect': 0, 'final_math_verified': True})
    if fixture.name == 'submission.pdf' and not EXTRA['mixed_content']:
        mixed, elapsed, mixed_job = streamed_scan(client, fixture.parent / 'mixed.pdf')
        assert mixed['total_words'] > 0 and mixed['overall_pct'] > 0
        EXTRA['mixed_content'].update(words=mixed['total_words'], segments=len(mixed['segments']),
                                      overall_pct=mixed['overall_pct'], seconds=elapsed)
    if fixture.name == 'ocr.pdf' and mode == 'fast' and not EXTRA['ocr_modes']:
        EXTRA['ocr_modes']['fast'] = {'words': report['total_words'], 'overall_pct': report['overall_pct']}
        accurate, accurate_elapsed, _ = streamed_scan(client, fixture, mode='accurate', allow_rescan=True)
        EXTRA['ocr_modes']['accurate'] = {'words': accurate['total_words'], 'overall_pct': accurate['overall_pct'], 'seconds': accurate_elapsed}
    return report, primary_elapsed, job_id


class App(qa.App):
    def __init__(self, *args, clean=True, **kwargs):
        self.clean = clean
        super().__init__(*args, clean=clean, **kwargs)

    def launch(self):
        result = super().launch()
        APPS[self.base] = self
        root_process = qa.psutil.Process(self.process.pid)
        listeners = []
        for process in [root_process, *root_process.children(recursive=True)]:
            try:
                for connection in process.net_connections('inet'):
                    if connection.status == qa.psutil.CONN_LISTEN and connection.laddr.port == self.port:
                        listeners.append(connection.laddr.ip)
            except qa.psutil.NoSuchProcess:
                pass
        assert listeners and all(qa.ipaddress.ip_address(address).is_loopback for address in listeners)
        self.metrics['listener_addresses'] = sorted(set(listeners))
        return result

    def wait_clean_close(self, evidence_dir, stage):
        admin = ADMINS[self.base]
        if stage in ('restore', 'restart'):
            report, elapsed, _ = streamed_scan(admin, evidence_dir / 'fixtures/submission.pdf', allow_rescan=True)
            assert report['overall_pct'] > 0, 'Restored references no longer match'
            EXTRA['recovery'][stage + '_scan'] = {'overall_pct': report['overall_pct'], 'seconds': elapsed}
        pending = admin.call('POST', '/api/analyze_async', data={'title': 'Expected empty-input failure', 'text': ''}).json()
        job_id = pending['task_id']
        def failed():
            body = admin.call('GET', '/api/tasks/' + job_id).json()
            return body if body['status'] in ('failed', 'error') else None
        status = qa.wait_for(failed, 30, 'Expected empty-text job failure')
        assert status.get('result') is None
        events = admin.call('GET', f'/api/tasks/{job_id}/events').text
        assert 'analysis_failed' in events and 'analysis_completed' not in events
        EXTRA['failed_jobs'].append({'stage': stage, 'failed': True, 'no_report': True})
        super().wait_clean_close(evidence_dir, stage)
        if stage == 'restore':
            # Simulate only stale job metadata in this disposable restored trial.
            # Originals/reports are unchanged; startup must not rerun lost work.
            database = self.directory / 'Database/papers.db'
            with closing(sqlite3.connect(database)) as db:
                db.execute("UPDATE job_records SET status='running', worker_pid=-1 WHERE id=?", (job_id,))
                db.commit()
            EXTRA['recovery']['job_id'] = job_id
            EXTRA['recovery']['injected_disposable_stale_metadata'] = True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('exe', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--browser', action='store_true')
    args = parser.parse_args()
    qa.App = App
    qa.scan = streamed_scan
    qa.Client.login = login
    qa.make_fixtures = make_fixtures
    result = qa.run(args.exe.resolve(), args.output.resolve(), True, False, args.browser)
    results_file = args.output / 'results.json'
    results = json.loads(results_file.read_text(encoding='utf-8'))
    results['release_sprint'] = EXTRA
    results['real_scanned_document'] = 'NOT EXECUTED: only generated raster OCR fixture available'
    results_file.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps({'exit': result, 'results': str(results_file), 'sse_cases': len(EXTRA['sse'])}))
    return result


if __name__ == '__main__':
    raise SystemExit(main())
