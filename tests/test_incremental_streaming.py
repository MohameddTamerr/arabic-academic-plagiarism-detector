"""Offline integration and wire-contract coverage for incremental scans."""
import json
import socket
import uuid
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.models.schema import JobRecord, ScanStreamRecord
from app.repositories import base_repo, report_repo
from app.services import job_queue_service as queue, scan_service, scan_stream_service as stream
from plagiarism_detector.reporting import report_builder

TEXT = 'تسهم إدارة المياه في تقليل آثار الجفاف وحماية المجتمعات الزراعية وتطوير أساليب الري الحديثة.'


@pytest.fixture
def client():
    app = create_app()
    app.config.update(TESTING=True, STRICT_AUTH=False)
    with app.test_client() as client:
        yield client


@pytest.fixture
def job(client):
    job_id, error = queue.enqueue_job('scan', requested_by='owner', max_attempts=1)
    assert error is None
    report_repo.create_scan_job(job_id, 'fixture', 'fixture', 'author')
    with base_repo.get_session() as session:
        row = session.get(JobRecord, job_id)
        row.status = 'running'
        row.attempt_count = 1
        row.started_at = datetime.now()
        session.commit()
    yield job_id
    with base_repo.get_session() as session:
        session.query(ScanStreamRecord).filter_by(job_id=job_id).delete()
        session.query(JobRecord).filter_by(id=job_id).delete()
        session.commit()


def events(response):
    return [json.loads(line[6:]) for line in response.get_data(as_text=True).splitlines() if line.startswith('data: ')]


def paragraph(number):
    return {'type': 'paragraph_result', 'paragraph_id': number, 'similarity_score': .82, 'status': 'completed'}


def test_sse_connection_and_incremental_progress(client, job):
    callback = stream.pipeline_callback(job)
    callback({'type': 'progress', 'stage': 'plagiarism_matching', 'completed': 0, 'total': 2, 'percentage': 0})
    first = client.get(f'/api/tasks/{job}/events')
    assert first.status_code == 200
    assert first.mimetype == 'text/event-stream'
    assert 'no-store' in first.headers['Cache-Control']
    assert not any(e['type'] == 'paragraph_result' for e in events(first))
    callback(paragraph(1))
    callback({'type': 'progress', 'stage': 'results_aggregation', 'completed': 2, 'total': 2, 'percentage': 100})
    second = events(client.get(f'/api/tasks/{job}/events'))
    assert [e['paragraph_id'] for e in second if e['type'] == 'paragraph_result'] == [1]
    assert not any(e['type'] == 'analysis_completed' for e in second)


def test_review_history_progress_replaces_retrieval_even_when_index_is_fast(job, monkeypatch):
    monkeypatch.setattr(stream.time, 'monotonic', lambda: 1.0)
    callback = stream.pipeline_callback(job)
    callback({'type': 'progress', 'stage': 'reference_retrieval', 'completed': 10, 'total': 100})
    callback({'type': 'progress', 'stage': 'review_history_index', 'completed': None, 'total': None})
    callback({'type': 'progress', 'stage': 'review_history_embeddings', 'completed': 0, 'total': 300})
    assert stream.read_batch(job)['progress']['stage'] == 'review_history_embeddings'
    callback({'type': 'progress', 'stage': 'review_history_embeddings', 'completed': 300, 'total': 300})
    assert stream.read_batch(job)['progress']['completed'] == 300
    callback({'type': 'progress', 'stage': 'reference_retrieval', 'completed': 30, 'total': 100})
    assert stream.read_batch(job)['progress']['completed'] == 30


def test_review_history_vectors_checkpoint_and_reuse_across_rebuilds(tmp_path, monkeypatch):
    import numpy as np
    import config
    from plagiarism_detector.detection import review_history_matcher

    texts = [f'مقطع مراجعة {index}' for index in range(260)]
    monkeypatch.setattr(config, 'SEMANTIC_CACHE_DIR', tmp_path)
    calls = []

    def embed(batch, role):
        assert role == 'passage'
        calls.append(len(batch))
        return np.repeat(np.array([float(value.split()[-1]) for value in batch], dtype=np.float32)[:, None],
                         384, axis=1)

    monkeypatch.setattr(review_history_matcher, 'compute_embeddings', embed)
    updates = []
    first = review_history_matcher._review_history_embeddings(texts, lambda *event: updates.append(event))
    assert updates == [(0, 260), (128, 260), (256, 260), (260, 260)]
    assert calls == [128, 128, 4]
    np.testing.assert_array_equal(first, review_history_matcher._review_history_embeddings(texts))
    assert calls == [128, 128, 4]

    (tmp_path / 'review_history' / 'vectors.npz').write_bytes(b'invalid cache')
    np.testing.assert_array_equal(first, review_history_matcher._review_history_embeddings(texts))
    assert calls == [128, 128, 4] * 2

    monkeypatch.setattr(config, 'SEMANTIC_MODEL_VERSION', 'another-version')
    np.testing.assert_array_equal(first, review_history_matcher._review_history_embeddings(texts))
    assert calls == [128, 128, 4] * 3


def test_reconnect_cursor_and_idempotent_storage(client, job):
    for number in range(1, 4):
        stream.write_event(job, paragraph(number))
        stream.write_event(job, paragraph(number))
    response = client.get(f'/api/tasks/{job}/events')
    cursor = [line[4:] for line in response.text.splitlines() if line.startswith('id: ')][-2]
    replay = events(client.get(f'/api/tasks/{job}/events', headers={'Last-Event-ID': cursor}))
    assert [e['paragraph_id'] for e in replay if e['type'] == 'paragraph_result'] == [3]
    with base_repo.get_session() as session:
        assert session.query(ScanStreamRecord).filter_by(job_id=job).count() == 3


def test_bounded_pagination_defers_completion(client, job):
    for number in range(1, stream.BATCH_SIZE + 2):
        stream.write_event(job, paragraph(number))
    queue.complete_job(job, report_id=None)
    response = client.get(f'/api/tasks/{job}/events')
    batch = events(response)
    assert sum(e['type'] == 'paragraph_result' for e in batch) == stream.BATCH_SIZE
    assert not any(e['type'] == 'analysis_completed' for e in batch)
    cursor = [line[4:] for line in response.text.splitlines() if line.startswith('id: ')][-1]
    replay = events(client.get(f'/api/tasks/{job}/events', headers={'Last-Event-ID': cursor}))
    assert sum(e['type'] == 'paragraph_result' for e in replay) == 1
    assert replay[-1]['type'] == 'analysis_completed'


@pytest.mark.parametrize('state,event_type', [('failed', 'analysis_failed'), ('cancelled', 'analysis_cancelled'), ('interrupted', 'analysis_interrupted')])
def test_terminal_states_and_no_further_writes(client, job, state, event_type):
    with base_repo.get_session() as session:
        session.get(JobRecord, job).status = state
        session.commit()
    assert events(client.get(f'/api/tasks/{job}/events'))[-1]['type'] == event_type
    assert scan_service.get_scan_status(job)['status'] == state
    with pytest.raises(stream.ScanCancelled):
        stream.write_event(job, paragraph(1))


def test_snapshot_coalescing_and_no_report_or_text_copies(job):
    for number in range(500):
        stream.write_event(job, {'type': 'progress', 'stage': 'plagiarism_matching', 'completed': number, 'total': 500, 'percentage': number / 5})
    with base_repo.get_session() as session:
        rows = session.query(ScanStreamRecord).filter_by(job_id=job).all()
        assert len(rows) == 1
        assert len(rows[0].data_json) < 256
    assert stream.read_batch(job)['progress']['completed'] == 499


def test_retry_generation_resets_cursor(client, job):
    stream.write_event(job, paragraph(1))
    first = client.get(f'/api/tasks/{job}/events')
    cursor = [line[4:] for line in first.text.splitlines() if line.startswith('id: ')][-1]
    with base_repo.get_session() as session:
        row = session.get(JobRecord, job)
        row.started_at += timedelta(seconds=1)
        session.commit()
    replay = events(client.get(f'/api/tasks/{job}/events', headers={'Last-Event-ID': cursor}))
    assert any(e['type'] == 'paragraph_result' and e['paragraph_id'] == 1 for e in replay)


@pytest.mark.parametrize('cursor', ['bad', '-1:0', '0:-1', '1:2:3', 'nan:1'])
def test_invalid_cursor(client, job, cursor):
    assert client.get(f'/api/tasks/{job}/events', headers={'Last-Event-ID': cursor}).status_code == 400


def test_authentication_ownership_and_missing_job(client, job):
    assert client.get('/api/tasks/does-not-exist/events').status_code == 404
    from app.models.schema import User
    with base_repo.get_session() as session:
        if not session.query(User).filter_by(username='owner').first():
            session.add(User(username='owner', full_name='Owner', password_hash='unused', role='data_entry'))
            session.commit()
    headers = {'X-User-Role': 'data_entry', 'X-User-Name': 'other'}
    assert client.get(f'/api/tasks/{job}/events', headers=headers).status_code == 403
    headers['X-User-Name'] = 'owner'
    assert client.get(f'/api/tasks/{job}/events', headers=headers).status_code == 200
    client.application.config['STRICT_AUTH'] = True
    assert client.get(f'/api/tasks/{job}/events').status_code == 401


def test_callback_results_only_after_global_validation_and_identical_report(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError('offline test attempted network access')
    monkeypatch.setattr(socket.socket, 'connect', no_network)
    pages = [{'page_number': 1, 'text': TEXT}, {'page_number': 2, 'text': 'قائمة المراجع والمصادر:\nعلي محمد، إدارة المياه في الدول العربية، دار المعرفة، 2020.'}]
    settings = {'enable_semantic_model': False, 'enable_experimental_ai_writing_analysis': True}
    expected = report_builder.analyze_academic_document(TEXT, pages, settings)
    validated = False
    original_filter = report_builder.classify_pages
    def filter_sections(pages, policy):
        nonlocal validated
        result = original_filter(pages, policy)
        validated = True
        return result
    monkeypatch.setattr(report_builder, 'classify_pages', filter_sections)
    seen = []
    def callback(event):
        if event['type'] == 'paragraph_result':
            assert validated
        seen.append(event)
    actual = report_builder.analyze_academic_document(TEXT, pages, settings, event_callback=callback)
    assert actual == expected
    assert actual['ai_analysis']['reason'] == 'no_validated_model'
    assert actual['ai_analysis']['estimated_ai_percentage'] is None
    paragraphs = [e for e in seen if e['type'] == 'paragraph_result']
    assert len(paragraphs) == len(actual['segments'])
    for event, segment in zip(paragraphs, actual['segments']):
        assert event['similarity_score'] == segment['score']
        assert event['classification'] == segment['status']
        assert event['is_bibliography'] == bool(segment.get('is_bibliography'))
    matching = [e for e in seen if e.get('stage') == 'plagiarism_matching']
    assert [e['completed'] for e in matching] == list(range(len(actual['segments']) + 1))


def test_worker_failure_cleanup_and_no_final_result(monkeypatch, client):
    job_id, _ = queue.enqueue_job('scan', max_attempts=1)
    report_repo.create_scan_job(job_id, 'fixture', 'fixture', 'author')
    scan_service._ACTIVE_SCANS[job_id] = {'status': 'running'}
    def fail(**kwargs):
        raise RuntimeError('injected analyzer failure')
    monkeypatch.setattr(scan_service, 'analyze_academic_document', fail)
    scan_service._execute_scan_pipeline(job_id, '', 'fixture', 'author', TEXT, '')
    assert job_id not in scan_service._ACTIVE_SCANS
    assert queue.get_job(job_id)['status'] == 'failed'
    assert events(client.get(f'/api/tasks/{job_id}/events'))[-1]['type'] == 'analysis_failed'
    assert scan_service.get_scan_status(job_id)['result'] is None


def test_mid_analysis_cancellation(monkeypatch, client):
    job_id, _ = queue.enqueue_job('scan', max_attempts=1)
    report_repo.create_scan_job(job_id, 'fixture', 'fixture', 'author')
    def cancel(**kwargs):
        queue.request_job_cancellation(job_id)
        kwargs['event_callback']({'type': 'progress', 'stage': 'plagiarism_matching', 'completed': 1, 'total': 2})
        raise AssertionError('must stop at cancellation checkpoint')
    monkeypatch.setattr(scan_service, 'analyze_academic_document', cancel)
    scan_service._execute_scan_pipeline(job_id, '', 'fixture', 'author', TEXT, '')
    assert queue.get_job(job_id)['status'] == 'cancelled'
    assert events(client.get(f'/api/tasks/{job_id}/events'))[-1]['type'] == 'analysis_cancelled'


def test_restart_recovers_queued_executor_jobs(client):
    job_id, _ = queue.enqueue_job('scan')
    queue.recover_interrupted_jobs()
    assert queue.get_job(job_id)['status'] == 'interrupted'


def test_retention_cleans_progress_and_paragraph_rows(job):
    stream.write_event(job, paragraph(1))
    queue.complete_job(job)
    with base_repo.get_session() as session:
        session.get(JobRecord, job).finished_at = datetime.now() - timedelta(days=40)
        session.commit()
    queue.cleanup_completed_jobs(30)
    assert stream.read_batch(job) is None
    with base_repo.get_session() as session:
        assert session.query(ScanStreamRecord).filter_by(job_id=job).count() == 0


def test_real_async_workflow_and_stream_reconnect_no_duplicate_jobs(monkeypatch, client):
    monkeypatch.setattr(socket.socket, 'connect', lambda *args: (_ for _ in ()).throw(AssertionError('network')))
    response = client.post('/api/analyze_async', data={'text': TEXT, 'title': 'stream fixture'})
    assert response.status_code == 200
    job_id = response.json['task_id']
    import time
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        result = scan_service.get_scan_status(job_id)
        if result['status'] in ('completed', 'failed', 'error'):
            break
        time.sleep(.05)
    assert result['status'] == 'completed', result
    final = result['result']
    before = queue.get_queue_stats()['completed_count']
    for _ in range(3):
        messages = events(client.get(f'/api/tasks/{job_id}/events'))
        assert messages[-1]['type'] == 'analysis_completed'
    assert queue.get_queue_stats()['completed_count'] == before
    assert final['overall_pct'] == report_repo.get_report(final['id'])['overall_pct']
    assert job_id not in scan_service._ACTIVE_SCANS


def test_concurrency_limit_and_cancel_queued_work(monkeypatch, client):
    import threading
    import config
    monkeypatch.setattr(config, 'MAX_CONCURRENT_SCANS', 1)
    first, _ = queue.enqueue_job('scan', max_attempts=1)
    second, _ = queue.enqueue_job('scan', max_attempts=1)
    entered = threading.Event()
    release = threading.Event()
    calls = []
    @scan_service._bounded_scan_execution
    def work(job_id):
        calls.append(job_id)
        entered.set()
        assert release.wait(5)
        queue.complete_job(job_id)
    worker1 = threading.Thread(target=work, args=(first,))
    worker2 = threading.Thread(target=work, args=(second,))
    try:
        worker1.start()
        assert entered.wait(5)
        worker2.start()
        queue.request_job_cancellation(second)
    finally:
        release.set()
        worker1.join(5)
        worker2.join(5)
    assert not worker1.is_alive() and not worker2.is_alive()
    assert calls == [first]
    assert queue.get_job(second)['status'] == 'cancelled'
