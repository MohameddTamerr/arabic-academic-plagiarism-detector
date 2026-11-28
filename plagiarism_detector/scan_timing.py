"""Opt-in local timings. Include only operational metadata."""

import json
import logging
import os
import time
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps

ENABLED = os.getenv('RAASID_SCAN_TIMING') == '1'
job = ContextVar('scan_timing_job', default=None)
page = ContextVar('scan_timing_page', default=None)
logger = logging.getLogger(__name__)


def _rss():
    try:
        import psutil
        return psutil.Process().memory_info().rss
    except (ImportError, OSError, RuntimeError):
        return None


@contextmanager
def stage(name, *, announce=False, **counts):
    if not ENABLED:
        yield counts
        return
    tags = {'stage': name, 'job_id': job.get(), 'page': page.get()}
    if announce:
        logger.info('scan_timing %s', json.dumps({**tags, **counts, 'status': 'started'}))
    start = time.perf_counter()
    cpu_start = time.thread_time()
    status = 'completed'
    try:
        yield counts
    except BaseException:
        status = 'error'
        raise
    finally:
        numbers = {
            'wall_ms': round((time.perf_counter() - start) * 1000, 2),
            'thread_cpu_ms': round((time.thread_time() - cpu_start) * 1000, 2),
        }
        logger.info('scan_timing %s', json.dumps({
            **tags, **counts, **numbers, 'status': status, 'rss_bytes': _rss(),
        }))


def timed(name, *, announce=False, count=None):
    """Decorate an ordinary function, avoiding even a timer when disabled."""
    def decorate(fn):
        if not ENABLED:
            return fn

        @wraps(fn)
        def call(*args, **kwargs):
            with stage(name, announce=announce) as metadata:
                result = fn(*args, **kwargs)
                if count is not None and isinstance(result, (list, tuple)):
                    metadata[count] = len(result)
                return result
        return call
    return decorate
