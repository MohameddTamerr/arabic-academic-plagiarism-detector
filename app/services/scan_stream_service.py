"""Durable, bounded SSE batches compatible with Waitress's fixed request pool."""
import json
import time

from app.models.schema import JobRecord, ScanStreamRecord
from app.repositories import base_repo
from plagiarism_detector import scan_timing

TERMINAL = {'completed', 'failed', 'cancelled', 'interrupted'}
BATCH_SIZE = 100


class ScanCancelled(Exception):
    pass


@scan_timing.timed('progress_persistence')
def _write_events(job_id, events):
    with base_repo.get_session() as session:
        job = session.get(JobRecord, job_id)
        if job is None or job.status not in {'running', 'queued'}:
            raise ScanCancelled()
        ids = {event.get('paragraph_id', 0) for event in events}
        existing = {row.paragraph_id: row for row in session.query(ScanStreamRecord).filter(
            ScanStreamRecord.job_id == job_id, ScanStreamRecord.paragraph_id.in_(ids))}
        for event in events:
            paragraph_id = event.get('paragraph_id', 0)
            row = existing.get(paragraph_id)
            if row is None:
                row = ScanStreamRecord(job_id=job_id, paragraph_id=paragraph_id)
                session.add(row)
                existing[paragraph_id] = row
            row.data_json = json.dumps(event, ensure_ascii=False)
        session.commit()


def write_event(job_id, event):
    if event['type'] in {'ai_research_progress', 'ai_research_result'}:
        with base_repo.get_session() as session:
            job = session.get(JobRecord, job_id)
            if job is None or job.status not in {'running', 'queued'}:
                raise ScanCancelled()
            row = session.get(ScanStreamRecord, (job_id, -1))
            if row is None:
                row = ScanStreamRecord(job_id=job_id, paragraph_id=-1)
                session.add(row)
            row.data_json = json.dumps(event, ensure_ascii=False)
        return
    _write_events(job_id, [event])


def pipeline_callback(job_id):
    """Coalesce progress to four writes/second; batch at most 32 summaries.

    Stage boundaries flush the buffer. No document text or model data is copied.
    Database writes also serve as cooperative cancellation checkpoints.
    """
    last_time = 0
    last_stage = None
    pending = []

    def callback(event):
        nonlocal last_time, last_stage
        now = time.monotonic()
        stage = event.get('stage')
        if event['type'] == 'paragraph_result':
            pending.append(event)
            if len(pending) < 32 and now - last_time < .25:
                return
        elif stage == last_stage and now - last_time < .25 and not (
            event.get('total') is not None and event.get('completed') == event['total']
        ):
            return
        else:
            pending.append(event)
        _write_events(job_id, pending)
        pending.clear()
        from app.services import job_queue_service
        job_queue_service.heartbeat_job(job_id)
        last_time = now
        if stage is not None:
            last_stage = stage
    return callback


def read_batch(job_id, after=0):
    """Read a consistent small snapshot without deserializing the full report."""
    with base_repo.get_session() as session:
        job = session.query(JobRecord.status, JobRecord.stage, JobRecord.safe_error_message,
                            JobRecord.report_id, JobRecord.started_at).filter(JobRecord.id == job_id).first()
        if job is None:
            return None
        state = session.get(ScanStreamRecord, (job_id, 0))
        experiment = session.get(ScanStreamRecord, (job_id, -1))
        rows = session.query(ScanStreamRecord).filter(
            ScanStreamRecord.job_id == job_id,
            ScanStreamRecord.paragraph_id > after,
        ).order_by(ScanStreamRecord.paragraph_id).limit(BATCH_SIZE + 1).all()
        return {
            'status': job.status, 'stage': job.stage, 'error': job.safe_error_message,
            'report_id': job.report_id, 'attempt': int(job.started_at.timestamp() * 1000000) if job.started_at else 0,
            'progress': json.loads(state.data_json) if state else None,
            'experiment': json.loads(experiment.data_json) if experiment else None,
            'paragraphs': [json.loads(row.data_json) for row in rows[:BATCH_SIZE]],
            'has_more': len(rows) > BATCH_SIZE,
        }


def encode_event(event, cursor=None):
    prefix = f'id: {cursor}\n' if cursor is not None else ''
    return prefix + 'data: ' + json.dumps(event, ensure_ascii=False) + '\n\n'


def sse_batch(job_id, after=0, attempt=None, *, include_experimental=False):
    """Finite SSE response: EventSource reconnects after retry, freeing WSGI slots.

    Cursor is attempt:paragraph, so retries reset results. Stage updates are
    snapshots and may repeat; paragraph rows replay strictly after the cursor.
    """
    token = scan_timing.job.set(job_id) if scan_timing.ENABLED else None
    try:
        with scan_timing.stage('sse_snapshot') as timing:
            batch = read_batch(job_id, after)
            if batch is not None and attempt is not None and attempt != batch['attempt']:
                after = 0
                batch = read_batch(job_id, after)
            timing['paragraphs'] = len(batch['paragraphs']) if batch else 0
    finally:
        if token is not None:
            scan_timing.job.reset(token)
    if batch is None:
        return
    generation = batch['attempt']
    yield 'retry: 1000\n\n'
    yield encode_event({'type': 'job_started', 'job_id': job_id,
                        'status': batch['status'], 'attempt': generation}, f'{generation}:{after}')
    progress = batch['progress']
    experiment = batch['experiment']
    if progress and progress.get('type', '').startswith('ai_research_'):
        experiment = {key: value for key, value in progress.items() if key != 'data'}
        progress = None
    if progress:
        yield encode_event(dict(progress, type='stage_changed'))
        yield encode_event(progress)
    else:
        yield encode_event({'type': 'progress', 'stage': 'document_uploaded',
                            'completed': None, 'total': None, 'percentage': None})
    if include_experimental and experiment:
        yield encode_event(experiment)
    for paragraph in batch['paragraphs']:
        yield encode_event(paragraph, f"{generation}:{paragraph['paragraph_id']}")
    if batch['status'] in TERMINAL and not batch['has_more']:
        event_type = {'completed': 'analysis_completed', 'failed': 'analysis_failed',
                      'cancelled': 'analysis_cancelled', 'interrupted': 'analysis_interrupted'}[batch['status']]
        yield encode_event({'type': event_type, 'status': batch['status'],
                            'report_id': batch['report_id'], 'error': batch['error']})
