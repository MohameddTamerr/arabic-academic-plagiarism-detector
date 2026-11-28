// Dedicated report and research archive. Surfaces active, queued, interrupted, and completed jobs.
let _reportListPollTimer = null;

async function loadReportList(page = 1) {
    if (_reportListPollTimer) {
        clearTimeout(_reportListPollTimer);
        _reportListPollTimer = null;
    }

    const body = document.getElementById('report-list-body');
    const pager = document.getElementById('report-list-pagination');
    if (!body) return;
    const params = new URLSearchParams({page, page_size: 20});
    for (const key of ['q', 'review_status', 'scan_status']) {
        const value = document.getElementById('report-filter-' + key)?.value;
        if (value) params.set(key, value);
    }
    const dateFrom = document.getElementById('reports-date-from')?.value;
    const dateTo = document.getElementById('reports-date-to')?.value;
    if (dateFrom) params.set('date_from', dateFrom);
    if (dateTo) params.set('date_to', dateTo);

    try {
        const response = await fetch('/api/reports?' + params);
        const data = await response.json();
        if (!response.ok) throw new Error(extractApiError(data, `HTTP ${response.status}`));
        body.replaceChildren();

        let hasActiveJobs = false;

        for (const report of data.reports) {
            const row = body.insertRow();
            const refNumber = report.reference_number || (report.has_report ? report.id : (report.scan_job_id ? 'مهمة ' + report.scan_job_id : '-'));
            const pctDisplay = report.has_report ? (report.overall_pct + '%') : '-';

            for (const value of [
                refNumber,
                report.title,
                report.author,
                report.created_at,
                report.scan_status_label,
                pctDisplay,
                report.review_status_label
            ]) {
                row.insertCell().textContent = value ?? '-';
            }

            const actions = document.createElement('div');
            actions.style.display = 'flex';
            actions.style.gap = '6px';
            actions.style.flexWrap = 'wrap';

            if (report.has_report && report.scan_status === 'completed') {
                const button = document.createElement('button');
                button.className = 'btn-secondary';
                button.textContent = 'عرض التقرير';
                button.onclick = () => openReport(report.id);
                actions.append(button);

                if (report.review_status === 'final_accepted') {
                    const certificateButton = document.createElement('button');
                    certificateButton.className = 'btn-success';
                    certificateButton.textContent = 'الشهادة';
                    certificateButton.onclick = () => openCertificate(report.id);
                    actions.append(certificateButton);
                }
            } else if (report.scan_status === 'running' || report.scan_status === 'processing' || report.scan_status === 'queued') {
                hasActiveJobs = true;
                const jid = report.scan_job_id;

                const watchBtn = document.createElement('button');
                watchBtn.className = 'btn-primary';
                watchBtn.style.padding = '4px 10px';
                watchBtn.style.fontSize = '12px';
                watchBtn.textContent = 'متابعة الفحص';
                watchBtn.onclick = () => {
                    if (window.ScanProgress && jid) {
                        window.ScanProgress.watch(jid, () => {
                            loadReportList(page);
                        });
                    }
                };
                actions.append(watchBtn);

                const cancelBtn = document.createElement('button');
                cancelBtn.className = 'btn-secondary';
                cancelBtn.style.padding = '4px 8px';
                cancelBtn.style.fontSize = '12px';
                cancelBtn.style.color = '#dc2626';
                cancelBtn.textContent = 'إلغاء';
                cancelBtn.onclick = async () => {
                    if (confirm('هل أنت متأكد من إلغاء فحص هذا البحث؟')) {
                        try {
                            const res = await fetch(`/api/jobs/${encodeURIComponent(jid)}/cancel`, {
                                method: 'POST',
                                headers: {'Content-Type': 'application/json'},
                                body: JSON.stringify({reason: 'طلب المستخدم من الأرشيف'})
                            });
                            const rdata = await res.json();
                            if (res.ok) {
                                alert('تم إلغاء المهمة بنجاح.');
                                loadReportList(page);
                            } else {
                                alert(rdata.message || 'تعذر الإلغاء');
                            }
                        } catch (e) {
                            alert('خطأ في الاتصال: ' + e.message);
                        }
                    }
                };
                actions.append(cancelBtn);
            } else if (report.scan_status === 'failed' || report.scan_status === 'interrupted' || report.scan_status === 'cancelled') {
                const jid = report.scan_job_id;
                const retryBtn = document.createElement('button');
                retryBtn.className = 'btn-secondary';
                retryBtn.style.padding = '4px 10px';
                retryBtn.style.fontSize = '12px';
                retryBtn.textContent = 'إعادة المحاولة';
                retryBtn.onclick = async () => {
                    try {
                        const res = await fetch(`/api/jobs/${encodeURIComponent(jid)}/retry`, {method: 'POST'});
                        const rdata = await res.json();
                        if (res.ok) {
                            alert('تمت إعادة جدولة الفحص بنجاح.');
                            if (window.ScanProgress && jid) {
                                window.ScanProgress.watch(jid, () => {
                                    loadReportList(page);
                                });
                            }
                            loadReportList(page);
                        } else {
                            alert(rdata.message || 'تعذر إعادة المحاولة');
                        }
                    } catch (e) {
                        alert('خطأ في الاتصال: ' + e.message);
                    }
                };
                actions.append(retryBtn);
            }

            row.insertCell().append(actions);
        }

        if (!data.reports.length) body.innerHTML = '<tr><td colspan="8">لا توجد أبحاث أو تقارير مطابقة</td></tr>';
        pager.replaceChildren();
        pager.append(document.createTextNode(`صفحة ${data.page} من ${data.total_pages} - ${data.total_items} بحث/تقرير `));
        for (const [label, target, enabled] of [['السابق', page - 1, data.has_prev], ['التالي', page + 1, data.has_next]]) {
            const button = document.createElement('button');
            button.className = 'btn-secondary'; button.textContent = label; button.disabled = !enabled;
            button.onclick = () => loadReportList(target); pager.append(button);
        }

        if (hasActiveJobs) {
            _reportListPollTimer = setTimeout(() => {
                const archivePanel = document.getElementById('report-archive-panel');
                if (archivePanel && !archivePanel.hidden) {
                    loadReportList(page);
                }
            }, 3000);
        }
    } catch (error) {
        body.replaceChildren();
        const cell = body.insertRow().insertCell(); cell.colSpan = 8;
        cell.textContent = 'تعذر تحميل الأبحاث: ' + error.message;
        console.error('Report archive failed', error);
    }
}

function closeReportDetail() {
    const panel = document.getElementById('report-detail-panel');
    const archive = document.getElementById('report-archive-panel');
    const switcher = document.getElementById('batch-switcher-bar');
    if (panel) panel.hidden = true;
    if (archive) archive.hidden = false;
    if (switcher) switcher.style.display = 'none';
    if (typeof loadReportList === 'function') loadReportList(1);
}
