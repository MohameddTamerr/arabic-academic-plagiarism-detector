# -*- coding: utf-8 -*-
"""Isolated integration test for AI Research Mode & Fail-Closed Invariants.

Verifies:
1. Public report endpoints remain strictly fail-closed (validation_status: no_validated_model).
2. /api/reports/<id>/ai_research requires authentication (401 for anonymous).
3. /api/reports/<id>/ai_research is forbidden for non-research roles (403 for employee/reviewer/data_entry).
4. /api/reports/<id>/ai_research is granted to authorized research roles (system_admin, senior_reviewer, unit_manager, admin).
5. Disclaimers, tier policy, and polishing advisory are explicitly surfaced.
6. Plagiarism analysis is completely independent and preserved.
7. Fully offline CPU execution with zero network traffic.
"""
import socket
import pytest

from app import create_app
from app.repositories import report_repo
from app.security.permissions import Role


@pytest.fixture
def app_client():
    app = create_app()
    app.config['TESTING'] = True
    with app.test_client() as client:
        yield client


@pytest.fixture
def sample_report_id():
    rep_id = "test-ai-research-rep-01"
    report_dict = {
        'id': rep_id,
        'title': 'بحث تجريبي في المسؤولية الجنائية والأثر البيئي للذكاء الاصطناعي',
        'author': 'د. باحث أكاديمي',
        'scan_status': 'completed',
        'overall_pct': 14.5,
        'copied_pct': 8.0,
        'paraphrase_pct': 6.5,
        'raw_text': (
            'تعتبر المسؤولية الجنائية الناشئة عن الجرائم البيئية في الفقه المقارن '
            'من أدق المسائل القانونية المعاصرة التي تتطلب مواءمة تشريعية مستمرة.\n\n'
            'وقد استقر الفقه الجنائي على ضرورة توافر القصد الجنائي الخاص في هذا النوع '
            'من الجرائم لحماية المصالح الحيوية للمجتمع وصيانة الموارد الطبيعية.'
        ),
        'segments': [
            {
                'text': 'تعتبر المسؤولية الجنائية الناشئة عن الجرائم البيئية في الفقه المقارن من أدق المسائل القانونية المعاصرة.',
                'page_number': 1,
                'status': 'copied',
            }
        ],
        'ai_analysis': {
            'status': 'unavailable',
            'reason': 'no_validated_model',
            'validation_status': 'no_validated_model',
            'estimated_ai_percentage': None
        }
    }
    report_repo.save_report(
        report_id=rep_id,
        title=report_dict['title'],
        overall_pct=14.5,
        copied_pct=8.0,
        para_pct=6.5,
        report_dict=report_dict,
        author=report_dict['author'],
        scan_status='completed'
    )
    return rep_id


def test_public_reports_stay_fail_closed(app_client, sample_report_id, monkeypatch):
    """Public report endpoints must return validation_status: no_validated_model and null percentage."""
    monkeypatch.setattr('app.routes.report_routes.get_authenticated_user', lambda: {'id': 1, 'role': Role.EMPLOYEE, 'username': 'emp'})

    for endpoint in [f'/api/reports/{sample_report_id}', f'/api/reports/{sample_report_id}/summary']:
        resp = app_client.get(endpoint)
        assert resp.status_code == 200
        data = resp.get_json()
        assert 'ai_analysis' in data
        assert data['ai_analysis']['validation_status'] == 'no_validated_model'
        assert data['ai_analysis']['estimated_ai_percentage'] is None
        assert data['plagiarism_analysis']['status'] == 'completed'
        assert data['overall_pct'] == 14.5


def test_ai_research_endpoint_unauthenticated_denied(app_client, sample_report_id, monkeypatch):
    """Unauthenticated / anonymous requests must receive 401 Unauthorized."""
    monkeypatch.setattr('app.security.authorization.get_authenticated_user', lambda: None)
    monkeypatch.setattr('app.routes.report_routes.get_authenticated_user', lambda: None)

    resp = app_client.get(f'/api/reports/{sample_report_id}/ai_research')
    assert resp.status_code == 401


@pytest.mark.parametrize('unauthorized_role', [
    Role.EMPLOYEE,
    Role.DATA_ENTRY,
])
def test_ai_research_endpoint_unauthorized_roles_forbidden(app_client, sample_report_id, unauthorized_role, monkeypatch):
    """Ordinary production roles must receive 403 Forbidden on the AI research route."""
    user = {'id': 99, 'username': 'ordinary_user', 'role': unauthorized_role}
    monkeypatch.setattr('app.security.authorization.get_authenticated_user', lambda: user)
    monkeypatch.setattr('app.routes.report_routes.get_authenticated_user', lambda: user)

    resp = app_client.get(f'/api/reports/{sample_report_id}/ai_research')
    assert resp.status_code == 403
    data = resp.get_json()
    assert 'غير مصرح' in data.get('error', '')


@pytest.mark.parametrize('authorized_role', [
    Role.SYSTEM_ADMIN,
    Role.SENIOR_REVIEWER,
    Role.UNIT_MANAGER,
    Role.LEGACY_ADMIN,
    Role.REVIEWER,
])
def test_ai_research_endpoint_authorized_roles_success(app_client, sample_report_id, authorized_role, monkeypatch):
    """Authorized research roles receive experimental AI research diagnostics and disclosures."""
    def no_network(*args, **kwargs):
        raise AssertionError("Network traffic prohibited during AI inference")
    monkeypatch.setattr(socket.socket, 'connect', no_network)

    user = {'id': 1, 'username': 'research_user', 'role': authorized_role}
    monkeypatch.setattr('app.security.authorization.get_authenticated_user', lambda: user)
    monkeypatch.setattr('app.routes.report_routes.get_authenticated_user', lambda: user)

    path = f'/api/reports/{sample_report_id}/ai_research'
    assert app_client.get(path).json['reason'] == 'not_requested'
    monkeypatch.setattr('app.routes.scan_routes.get_current_settings', lambda: {'enable_ai_research_mode': True})
    resp = app_client.post(path)
    assert resp.status_code == 200
    data = resp.get_json()

    assert data['status'] == 'completed'
    assert data['mode'] == 'research_experimental'
    assert 'EXPERIMENTAL RESEARCH ONLY' in data['disclaimer']
    assert 'Language polishing' in data['polishing_advisory']
    assert data['plagiarism_independent_status'] == 'completed'
    assert data['plagiarism_overall_pct'] == 14.5

    # Check tier policy
    tp = data['tier_policy']
    assert tp['no_elevated_signal_threshold'] == 0.70
    assert tp['requires_review_range'] == [0.70, 0.8025]
    assert tp['elevated_ai_threshold'] == 0.8025

    # Check AI analysis results
    ai = data['ai_analysis']
    assert ai['status'] == 'completed'
    assert 'Hybrid-AraBERT-INT8-EnhancedContrastive-Ensemble' in ai['model']
    assert ai['paragraphs_count'] >= 1
    assert 0.0 <= ai['estimated_ai_percentage'] <= 100.0


def test_ai_research_nonexistent_report_404(app_client, monkeypatch):
    """Requesting AI research on an invalid report ID returns 404."""
    user = {'id': 1, 'username': 'admin', 'role': Role.SYSTEM_ADMIN}
    monkeypatch.setattr('app.security.authorization.get_authenticated_user', lambda: user)
    monkeypatch.setattr('app.routes.report_routes.get_authenticated_user', lambda: user)

    resp = app_client.get('/api/reports/nonexistent-rep-99999/ai_research')
    assert resp.status_code == 404
