/* Offline viewer: bundled application controls and local PyMuPDF page images. */
let pdfView = {base: '', page: 1, count: 0, scale: 1, request: 0, highlights: [], currentHighlight: null, evidenceIndex: [], evidencePosition: -1, evidenceIndexLoaded: false, highlightFilters: {all: true, copied: true, paraphrased: true, cited: true}};
let pdfViewBeforeModal = null;
let pdfHighlights = {};  // Cache highlights per page
const pdfPageCache = new Map();
const pdfImageLoads = new WeakMap();
let pdfCacheBytes = 0;
const maxPdfCacheBytes = 24 * 1024 * 1024;

function pdfPageUrl(base, query, page) {
    return base + '/page' + (query ? query + '&' : '?') + 'page=' + page;
}

async function fetchPdfPage(url, signal, prefetch = false, reload = false) {
    if (pdfPageCache.has(url)) {
        const blob = pdfPageCache.get(url);
        pdfPageCache.delete(url);
        pdfPageCache.set(url, blob);
        return blob;
    }
    const response = await fetch(url, {
        signal,
        priority: prefetch ? 'low' : 'high',
        cache: reload ? 'reload' : 'default',
    });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    const blob = await response.blob();
    if (!blob.type.startsWith('image/')) throw new Error('تعذر قراءة صورة الصفحة');
    if (signal.aborted) throw new DOMException('Aborted', 'AbortError');
    if (blob.size <= maxPdfCacheBytes) {
        pdfCacheBytes -= pdfPageCache.get(url)?.size || 0;
        pdfPageCache.delete(url);
        pdfPageCache.set(url, blob);
        pdfCacheBytes += blob.size;
        while (pdfPageCache.size > 12 || pdfCacheBytes > maxPdfCacheBytes) {
            const oldest = pdfPageCache.keys().next().value;
            pdfCacheBytes -= pdfPageCache.get(oldest).size;
            pdfPageCache.delete(oldest);
        }
    }
    return blob;
}

function cancelPdfImage(image) {
    pdfImageLoads.get(image)?.controller.abort();
}

function clearPdfPageCache() {
    pdfPageCache.clear();
    pdfCacheBytes = 0;
}

async function displayPdfImage(image, base, query, page, count) {
    const url = pdfPageUrl(base, query, page);
    const existing = pdfImageLoads.get(image);
    if (existing?.url === url && !existing.controller.signal.aborted) return existing.ready;

    cancelPdfImage(image);
    const controller = new AbortController();
    const {signal} = controller;
    const load = {url, controller};
    pdfImageLoads.set(image, load);
    load.ready = (async () => {
        try {
            for (let attempt = 0; ; attempt++) {
                try {
                    const blob = await fetchPdfPage(url, signal, false, attempt > 0);
                    if (signal.aborted) return false;
                    const objectUrl = URL.createObjectURL(blob);
                    try {
                        image.src = objectUrl;
                        await image.decode();
                    } catch (error) {
                        if (!signal.aborted) {
                            pdfCacheBytes -= pdfPageCache.get(url)?.size || 0;
                            pdfPageCache.delete(url);
                        }
                        throw error;
                    } finally {
                        URL.revokeObjectURL(objectUrl);
                    }
                    break;
                } catch (error) {
                    if (signal.aborted) return false;
                    if (attempt === 2) throw error;
                    await new Promise(resolve => setTimeout(resolve, 250 * (attempt + 1)));
                    if (signal.aborted) return false;
                }
            }
            if (signal.aborted) return false;
            (async () => {
                for (const nearby of [page + 1, page - 1]) {
                    if (signal.aborted) break;
                    if (nearby >= 1 && nearby <= count) {
                        try { await fetchPdfPage(pdfPageUrl(base, query, nearby), signal, true); }
                        catch (_) { /* Adjacent pages can still be requested on demand. */ }
                    }
                }
            })();
            return true;
        } catch (error) {
            if (pdfImageLoads.get(image) === load) pdfImageLoads.delete(image);
            throw error;
        }
    })();
    return load.ready;
}

async function openInternalPdf(kind, id, page = 1, fileIndex = null, targetEvidenceId = null) {
    const request = ++pdfView.request;
    const query = fileIndex == null ? '' : '?file_index=' + encodeURIComponent(fileIndex);
    const base = '/api/pdf/' + kind + '/' + encodeURIComponent(id);
    try {
        const response = await fetch(base + '/info' + (query ? query + '&' : '?') + 'count_only=1');
        const info = await response.json();
        if (!response.ok) throw new Error(getErrorMessage(info, 'ملف PDF غير متاح'));
        if (request !== pdfView.request) return;
        const modal = document.getElementById('internal-pdf-modal');
        if (modal.style.display !== 'flex') pdfViewBeforeModal = {view: pdfView, highlights: pdfHighlights};
        const range = kind === 'report' && _currentReportData?.id === id
            ? _currentReportData.file_page_ranges?.find(item => item.file_index === fileIndex) : null;
        pdfView = {base, query, range, page: Math.max(1, Math.min(Number(page) || 1, info.page_count)), count: info.page_count, scale: 1, request, highlights: [], currentHighlight: null, evidenceIndex: [], evidencePosition: -1, evidenceIndexLoaded: false, highlightFilters: {all: true, copied: true, paraphrased: true, cited: true}, targetEvidenceId};
        pdfHighlights = {};
        modal.style.display = 'flex';
        updateEvidenceNavigation();
        showPdfPage();
    } catch (error) { showToast(error.message || 'تعذر عرض PDF', 'error'); }
}

async function loadPdfHighlights() {
    if (!pdfView.base || pdfView.query === undefined) return [];

    const view = pdfView;
    const cache = pdfHighlights;
    const cacheKey = view.page;
    if (pdfHighlights[cacheKey]) return pdfHighlights[cacheKey];

    try {
        const url = view.base + '/highlights' + (view.query ? view.query + '&' : '?') + 'page=' + cacheKey;
        const response = await fetch(url);
        if (!response.ok) return [];
        const data = await response.json();
        if (pdfView !== view || pdfHighlights !== cache) return [];
        cache[cacheKey] = data.highlights || [];
        const keys = Object.keys(cache);
        if (keys.length > 20) delete cache[keys.find(key => Number(key) !== cacheKey)];
        return cache[cacheKey];
    } catch (error) {
        console.error('Failed to load highlights:', error);
        return [];
    }
}

function closeInternalPdf() {
    document.getElementById('internal-pdf-modal').style.display = 'none';
    cancelPdfImage(document.getElementById('internal-pdf-image'));
    const request = pdfView.request + 1;
    if (pdfViewBeforeModal) {
        pdfView = pdfViewBeforeModal.view;
        pdfHighlights = pdfViewBeforeModal.highlights;
        pdfViewBeforeModal = null;
        updateEvidenceNavigation();
        showInlinePdfPage();
    }
    pdfView.request = request;
}

function showPdfPage() {
    const modal = document.getElementById('internal-pdf-modal');
    if (modal?.style.display === 'flex') showReportPdfPage(false);
}

function getHighlightStatus(highlight) {
    const status = String(highlight.status || '').toLowerCase();
    const matchType = (highlight.match_type || '').toUpperCase();
    if (status === 'copied' || matchType === 'EXACT' || matchType === 'DIRECT' || matchType === 'DIRECT COPY') return 'copied';
    if (status === 'paraphrased' || matchType === 'PARAPHRASE') return 'paraphrased';
    if (status === 'cited' || matchType === 'CITED' || matchType === 'CITED QUOTE') return 'cited';
    return null;
}

function shouldShowHighlight(highlight) {
    const status = getHighlightStatus(highlight);
    return Boolean(status) && (pdfView.highlightFilters.all || pdfView.highlightFilters[status]);
}

function renderPdfHighlights(highlights) {
    const image = document.getElementById('internal-pdf-image');
    const container = image.parentElement;
    let overlay = document.getElementById('pdf-highlights-overlay');

    if (!overlay) {
        overlay = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        overlay.id = 'pdf-highlights-overlay';
        overlay.style.cssText = 'position:absolute; top:0; left:0; cursor:pointer; pointer-events:auto;';
        if (container.style.position !== 'relative' && container.style.position !== 'absolute') {
            container.style.position = 'relative';
        }
        container.appendChild(overlay);
    }

    overlay.setAttribute('width', image.offsetWidth || image.width);
    overlay.setAttribute('height', image.offsetHeight || image.height);
    overlay.innerHTML = '';

    const imgWidth = image.offsetWidth || image.width;
    const imgHeight = image.offsetHeight || image.height;
    highlights.forEach((h, idx) => {
        if (!h.rect || h.rect.length < 4 || !shouldShowHighlight(h)) return;

        const [x0, y0, x1, y1] = h.rect;
        const coordinateWidth = Number(h.page_width) || ((image.naturalWidth || 1) / 1.25);
        const coordinateHeight = Number(h.page_height) || ((image.naturalHeight || 1) / 1.25);
        const scaleX = imgWidth / coordinateWidth;
        const scaleY = imgHeight / coordinateHeight;
        const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        rect.setAttribute('x', x0 * scaleX);
        rect.setAttribute('y', y0 * scaleY);
        rect.setAttribute('width', Math.max(1, (x1 - x0) * scaleX));
        rect.setAttribute('height', Math.max(1, (y1 - y0) * scaleY));
        rect.setAttribute('fill', h.color);
        rect.setAttribute('fill-opacity', '0.35');
        rect.setAttribute('stroke', 'none');
        rect.style.cursor = 'pointer';
        rect.style.transition = 'fill-opacity 0.15s';
        rect.title = `${h.status}: ${h.source_title}`;
        rect.dataset.highlightIndex = idx;
        rect.dataset.highlightData = JSON.stringify(h);

        rect.addEventListener('mouseover', () => {
            rect.setAttribute('fill-opacity', '0.55');
        });
        rect.addEventListener('mouseout', () => {
            if (rect.dataset.focused !== 'true') {
                rect.setAttribute('fill-opacity', '0.35');
            }
        });
        rect.addEventListener('click', (e) => {
            e.stopPropagation();
            focusHighlight(rect);
            showHighlightEvidence(h);
        });

        overlay.appendChild(rect);
    });

    pdfView.highlights = highlights;
}

function focusHighlight(rectElement) {
    // Remove focus from previous highlight
    const prevFocused = document.querySelector('[data-focused="true"]');
    if (prevFocused) {
        prevFocused.setAttribute('data-focused', 'false');
        prevFocused.setAttribute('fill-opacity', '0.35');
    }

    // Focus new highlight with pulse effect
    rectElement.setAttribute('data-focused', 'true');
    rectElement.setAttribute('fill-opacity', '0.65');
    rectElement.style.animation = 'pdf-highlight-pulse 0.5s ease-out';
}

function focusHighlightByEvidenceId(evidenceId, overlayId = 'pdf-highlights-overlay') {
    // Match highlight by text content
    const overlay = document.getElementById(overlayId);
    if (!overlay) return false;

    const rects = overlay.querySelectorAll('rect');
    for (const rect of rects) {
        try {
            const data = JSON.parse(rect.dataset.highlightData || '{}');
            const needle = String(evidenceId || '').trim().substring(0, 20);
            if (needle && data.text && data.text.includes(needle)) {
                focusHighlight(rect);
                rect.scrollIntoView({behavior: 'smooth', block: 'center', inline: 'center'});
                return true;
            }
        } catch (e) {}
    }
    return false;
}

function buildSourceEvidenceUrl(sourceId, sourcePage, matchedText, sourceTitle, sourceReportId = null) {
    const targetId = sourceReportId || sourceId;
    if (targetId === null || targetId === undefined || targetId === '') return '';
    const params = new URLSearchParams();
    params.set('page', Math.max(1, Number(sourcePage) || 1));
    params.set('text', String(matchedText || '').slice(0, 4000));
    params.set('title', String(sourceTitle || 'الرسالة أو الجزء المصدر'));
    const route = sourceReportId ? '/source-report-viewer/' : '/source-viewer/';
    return `${route}${encodeURIComponent(targetId)}?${params.toString()}`;
}

function openSourceEvidence(sourceId, sourcePage, matchedText, sourceTitle) {
    const url = buildSourceEvidenceUrl(sourceId, sourcePage, matchedText, sourceTitle);
    if (!url) {
        showToast('بيانات الرسالة أو الجزء المصدر غير متاحة لهذا الشاهد', 'warning');
        return;
    }
    window.open(url, '_blank', 'noopener,noreferrer');
}

function showHighlightEvidence(highlight) {
    const status = getHighlightStatus(highlight);
    let badge = 'اقتباس موثق';
    if (status === 'copied') badge = 'نسخ مباشر';
    else if (status === 'paraphrased') badge = 'إعادة صياغة';

    let popup = document.getElementById('pdf-highlight-popup');
    if (!popup) {
        popup = document.createElement('div');
        popup.id = 'pdf-highlight-popup';
        popup.style.cssText = `
            position: fixed;
            bottom: 20px;
            left: 20px;
            background: white;
            border: 1px solid #cbd5e1;
            border-radius: 8px;
            padding: 16px;
            max-width: 400px;
            max-height: 300px;
            overflow-y: auto;
            box-shadow: 0 4px 12px rgba(0,0,0,0.15);
            z-index: 12100;
            font-family: 'Segoe UI', Tahoma, Arial, 'Traditional Arabic', sans-serif;
            direction: rtl;
        `;
        document.body.appendChild(popup);
    }

    const sourceUrl = buildSourceEvidenceUrl(
        highlight.source_id,
        highlight.source_page,
        highlight.matched_text,
        highlight.source_title,
        highlight.source_report_id
    );
    const sourceTitle = escapeHtml(highlight.source_title || 'مرجع غير متاح');
    popup.innerHTML = `
        <div style="display: flex; justify-content: space-between; align-items: start; margin-bottom: 12px; gap: 8px;">
            <div>
                <div style="background: ${highlight.color}; color: white; font-size: 11px; font-weight: 700; padding: 2px 8px; border-radius: 4px; display: inline-block; margin-bottom: 8px;">
                    ${badge}
                </div>
                ${sourceUrl
                    ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer" style="font-weight:700; color:#0f2b5c; font-size:13px; text-decoration:underline;">${sourceTitle}</a>`
                    : `<div style="font-weight:700; color:#0f2b5c; font-size:13px;">${sourceTitle}</div>`}
                <div style="font-size: 12px; color: #64748b;">${escapeHtml(highlight.source_author || 'غير متاح')}</div>
            </div>
            <button style="background: none; border: none; cursor: pointer; padding: 4px; display: inline-flex; align-items: center; justify-content: center; color: #64748b;" onclick="this.closest('#pdf-highlight-popup').style.display = 'none';" title="إغلاق"><svg style="width:14px;height:14px;stroke:currentColor;stroke-width:2.2;" viewBox="0 0 24 24" fill="none" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"></line><line x1="6" y1="6" x2="18" y2="18"></line></svg></button>
        </div>
        <div style="border-top: 1px solid #e2e8f0; padding-top: 12px; margin-top: 12px;">
            <div style="font-size: 11px; font-weight: 700; color: #475569; margin-bottom: 4px;">التطابق: ${highlight.pct ? highlight.pct + '%' : 'غير متاح'}</div>
            <div style="font-size: 11px; font-weight: 700; color: #475569; margin-bottom: 8px;">صفحة المرجع: ${highlight.source_page || 'غير محدد'}</div>
            <div style="font-size: 12px; background: #f8fafc; padding: 8px; border-radius: 4px; margin-bottom: 8px; color: #0f172a;" dir="auto">
                ${escapeHtml(highlight.matched_text || '')}
            </div>
            ${sourceUrl ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer" style="display:block; text-align:center; background:#102f63; color:white; text-decoration:none; padding:7px 10px; border-radius:6px; font-size:12px; font-weight:700;">فتح المصدر في نافذة جديدة</a>` : ''}
        </div>
    `;
    popup.style.display = 'block';
}

function changePdfPage(delta) {
    pdfView.page = Math.max(1, Math.min(pdfView.count, pdfView.page + delta));
    showPdfPage();
    showInlinePdfPage();
}
function jumpPdfPage(value) { pdfView.page = Math.max(1, Math.min(pdfView.count, Math.trunc(Number(value)) || 1)); showPdfPage(); showInlinePdfPage(); }

async function loadPdfEvidenceIndex() {
    if (pdfView.evidenceIndexLoaded) return pdfView.evidenceIndex || [];
    if (!pdfView.base) return [];
    try {
        const view = pdfView;
        const url = view.base + '/evidence-index' + (view.query || '');
        const response = await fetch(url);
        const data = await response.json();
        if (!response.ok) throw new Error(getErrorMessage(data, 'تعذر تحميل مواضع التطابق'));
        if (view !== pdfView) return [];
        pdfView.evidenceIndex = Array.isArray(data.items) ? data.items : [];
        pdfView.evidenceIndexLoaded = true;
        if (pdfView.evidencePosition < 0 && pdfView.evidenceIndex.length) {
            const currentIdx = pdfView.evidenceIndex.findIndex(item => item.page === pdfView.page);
            pdfView.evidencePosition = currentIdx !== -1 ? currentIdx : 0;
        }
        updateEvidenceNavigation();
        return pdfView.evidenceIndex;
    } catch (error) {
        console.error('Failed to load evidence index:', error);
        showToast(error.message || 'تعذر تحميل مواضع التطابق', 'warning');
        return [];
    }
}

function updateEvidenceNavigation() {
    const total = (pdfView.evidenceIndex || []).length;
    const current = total && pdfView.evidencePosition >= 0 ? pdfView.evidencePosition + 1 : 0;
    ['inline-evidence-position', 'modal-evidence-position'].forEach(id => {
        const label = document.getElementById(id);
        if (label) label.textContent = `${current} / ${total}`;
    });
    ['inline-evidence-prev', 'modal-evidence-prev'].forEach(id => {
        const button = document.getElementById(id);
        if (button) button.disabled = !total || pdfView.evidencePosition <= 0;
    });
    ['inline-evidence-next', 'modal-evidence-next'].forEach(id => {
        const button = document.getElementById(id);
        if (button) button.disabled = !total || (pdfView.evidencePosition >= total - 1 && pdfView.evidencePosition >= 0);
    });
}

async function jumpToEvidence(direction = 1, first = false) {
    const items = await loadPdfEvidenceIndex();
    if (!items.length) {
        showToast('لا توجد مواضع تطابق قابلة للتحديد داخل المستند', 'info');
        return;
    }
    let targetPosition;
    if (first || pdfView.evidencePosition < 0) targetPosition = 0;
    else targetPosition = Math.max(0, Math.min(items.length - 1, pdfView.evidencePosition + direction));

    pdfView.evidencePosition = targetPosition;
    const target = items[targetPosition];
    pdfView.page = target.page;
    pdfView.targetEvidenceId = target.text;
    updateEvidenceNavigation();
    showInlinePdfPage();

    const modal = document.getElementById('internal-pdf-modal');
    if (modal && getComputedStyle(modal).display !== 'none') showPdfPage();
}

function jumpToFirstEvidence() { jumpToEvidence(1, true); }
function zoomPdf(delta) { pdfView.scale = Math.max(.25, Math.min(3, pdfView.scale + delta)); showPdfPage(); showInlinePdfPage(); }
function fitPdfWidth() {
    const modal = document.getElementById('internal-pdf-modal');
    const modalOpen = modal && getComputedStyle(modal).display !== 'none';
    const image = document.getElementById(modalOpen ? 'internal-pdf-image' : 'inline-pdf-image');
    const viewport = document.getElementById(modalOpen ? 'pdf-container' : 'inline-pdf-container');
    const naturalWidth = image?.naturalWidth || 0;
    const availableWidth = Math.max(1, (viewport?.clientWidth || naturalWidth) - 40);
    pdfView.scale = naturalWidth ? Math.max(.25, Math.min(3, availableWidth / naturalWidth)) : 1;
    showPdfPage();
    showInlinePdfPage();
}

function toggleHighlightFilter(status) {
    if (status === 'all') {
        const allOn = pdfView.highlightFilters.all;
        pdfView.highlightFilters = {all: !allOn, copied: !allOn, paraphrased: !allOn, cited: !allOn};
    } else {
        pdfView.highlightFilters[status] = !pdfView.highlightFilters[status];
        pdfView.highlightFilters.all = pdfView.highlightFilters.copied && pdfView.highlightFilters.paraphrased && pdfView.highlightFilters.cited;
    }
    const highlights = pdfHighlights[pdfView.page] || [];
    renderPdfHighlights(highlights);
    renderInlinePdfHighlights(highlights);
    updateFilterButtons();
}

function updateFilterButtons() {
    ['all', 'copied', 'paraphrased', 'cited'].forEach(status => {
        [`pdf-filter-${status}`, `inline-pdf-filter-${status}`].forEach(id => {
            const btn = document.getElementById(id);
            if (btn) {
                btn.style.opacity = pdfView.highlightFilters[status] ? '1' : '0.4';
                btn.style.borderColor = pdfView.highlightFilters[status] ? '#ffffff' : '#64748b';
            }
        });
    });
}

async function exportHighlightedPdf() {
    if (!pdfView.base) return;
    showToast('جاري تصدير PDF مع الشواهد...', 'info');
    try {
        const url = pdfView.base + '/export' + (pdfView.query || '');
        const response = await fetch(url);
        if (!response.ok) throw new Error('فشل التصدير');
        const blob = await response.blob();
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = 'document_highlighted.pdf';
        link.click();
        URL.revokeObjectURL(link.href);
        showToast('تم تنزيل PDF بنجاح', 'success');
    } catch (error) {
        showToast('فشل في تنزيل PDF: ' + error.message, 'error');
    }
}

function setInlinePdfPageState(mode, message = '') {
    const state = document.getElementById('inline-pdf-page-state');
    const text = document.getElementById('inline-pdf-page-state-text');
    const spinner = document.getElementById('inline-pdf-page-spinner');
    const retry = document.getElementById('inline-pdf-page-retry');
    if (!state) return;
    state.style.display = mode === 'hidden' ? 'none' : 'flex';
    if (text && message) text.textContent = message;
    if (spinner) spinner.style.display = mode === 'loading' ? 'block' : 'none';
    if (retry) retry.style.display = mode === 'error' ? 'inline-flex' : 'none';
}

function showInlinePdfPage() {
    const image = document.getElementById('inline-pdf-image');
    if (image?.offsetParent && document.getElementById('internal-pdf-modal')?.style.display !== 'flex') {
        showReportPdfPage(true);
    }
}

async function showReportPdfPage(inline) {
    const prefix = inline ? 'inline-pdf-' : 'internal-pdf-';
    const image = document.getElementById(prefix + 'image');
    const overlayId = inline ? 'inline-pdf-highlights-overlay' : 'pdf-highlights-overlay';
    const render = inline ? renderInlinePdfHighlights : renderPdfHighlights;
    const view = pdfView;
    const {base, query, page, count, scale} = view;
    if (!base || !count) return;
    const url = pdfPageUrl(base, query, page);
    const isCurrent = () => pdfView === view && view.page === page &&
        pdfImageLoads.get(image)?.url === url && !pdfImageLoads.get(image).controller.signal.aborted;

    image.style.width = (scale * 100) + '%';
    document.getElementById(prefix + 'number').value = page;
    const fileIndex = query ? Number(new URLSearchParams(query).get('file_index')) : null;
    const section = base === '/api/pdf/report/' + _currentReportData?.id && _currentReportData?.academic_sections?.find(item =>
        item.page_number === page && (item.file_index ?? 0) === (fileIndex ?? 0));
    const sectionNote = section?.excluded ? '، مستبعدة من حساب التشابه' :
        section?.needs_confirmation ? '، تحتاج إلى مراجعة' : '';
    const localTotal = 'من ' + count + sectionNote;
    let thesisNote = '';
    if (_currentReportData?.file_page_ranges?.length > 1 && (!query || !query.includes('file_index='))) {
        const currentRange = _currentReportData.file_page_ranges.find(r =>
            page > r.offset && page <= (r.offset + r.page_count)
        );
        if (currentRange) {
            const localP = page - currentRange.offset;
            const fname = currentRange.original_filename || _currentReportData.file_names?.[currentRange.file_index] || '';
            thesisNote = ' (' + fname + ': ص ' + localP + ' من ' + currentRange.page_count + ')';
        }
    }
    document.getElementById(prefix + 'total').textContent = view.range?.page_count
        ? localTotal + '، صفحة الرسالة ' + (view.range.offset + page) : (localTotal + thesisNote);
    document.getElementById(prefix + 'prev').disabled = page <= 1;
    document.getElementById(prefix + 'next').disabled = page >= count;
    if (image.dataset.pageUrl !== url) {
        document.getElementById(overlayId)?.replaceChildren();
        if (inline) setInlinePdfPageState('loading', 'جارٍ تحميل الصفحة...');
    }

    try {
        if (!await displayPdfImage(image, base, query, page, count) || !isCurrent()) return;
        image.dataset.pageUrl = url;
        if (inline) setInlinePdfPageState('hidden');
        const highlights = await loadPdfHighlights();
        if (!isCurrent()) return;
        render(highlights);
        if (!view.evidenceIndexLoaded && !view.loadingEvidenceIndex) {
            view.loadingEvidenceIndex = true;
            loadPdfEvidenceIndex().finally(() => { view.loadingEvidenceIndex = false; });
        }
        if (view.targetEvidenceId && focusHighlightByEvidenceId(view.targetEvidenceId, overlayId)) {
            view.targetEvidenceId = null;
        }
        const position = view.evidenceIndex?.findIndex(item => item.page === page) ?? -1;
        if (!view.evidenceIndex?.[view.evidencePosition] || view.evidenceIndex[view.evidencePosition].page !== page) {
            if (position >= 0) view.evidencePosition = position;
            updateEvidenceNavigation();
        }
    } catch (error) {
        if (pdfView !== view || view.page !== page) return;
        if (inline) setInlinePdfPageState('error', 'تعذّر عرض الصفحة. أعد المحاولة.');
        else if (image.offsetParent) showToast('تعذّر عرض الصفحة.', 'error');
    }
}

function renderInlinePdfHighlights(highlights) {
    const image = document.getElementById('inline-pdf-image');
    if (!image) return;
    const container = image.parentElement;
    let overlay = document.getElementById('inline-pdf-highlights-overlay');

    if (!overlay) {
        overlay = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        overlay.id = 'inline-pdf-highlights-overlay';
        overlay.style.cssText = 'position:absolute; top:0; left:0; cursor:pointer; pointer-events:auto;';
        if (container.style.position !== 'relative' && container.style.position !== 'absolute') {
            container.style.position = 'relative';
        }
        container.appendChild(overlay);
    }

    overlay.setAttribute('width', image.offsetWidth || image.width);
    overlay.setAttribute('height', image.offsetHeight || image.height);
    overlay.innerHTML = '';

    const imgWidth = image.offsetWidth || image.width;
    const imgHeight = image.offsetHeight || image.height;
    highlights.forEach((h, idx) => {
        if (!h.rect || h.rect.length < 4 || !shouldShowHighlight(h)) return;

        const [x0, y0, x1, y1] = h.rect;
        const coordinateWidth = Number(h.page_width) || ((image.naturalWidth || 1) / 1.25);
        const coordinateHeight = Number(h.page_height) || ((image.naturalHeight || 1) / 1.25);
        const scaleX = imgWidth / coordinateWidth;
        const scaleY = imgHeight / coordinateHeight;
        const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
        rect.setAttribute('x', x0 * scaleX);
        rect.setAttribute('y', y0 * scaleY);
        rect.setAttribute('width', Math.max(1, (x1 - x0) * scaleX));
        rect.setAttribute('height', Math.max(1, (y1 - y0) * scaleY));
        rect.setAttribute('fill', h.color);
        rect.setAttribute('fill-opacity', '0.35');
        rect.setAttribute('stroke', 'none');
        rect.style.cursor = 'pointer';
        rect.style.transition = 'fill-opacity 0.15s';
        rect.title = `${h.status}: ${h.source_title}`;
        rect.dataset.highlightIndex = idx;
        rect.dataset.highlightData = JSON.stringify(h);

        rect.addEventListener('mouseover', () => {
            rect.setAttribute('fill-opacity', '0.55');
        });
        rect.addEventListener('mouseout', () => {
            if (rect.dataset.focused !== 'true') {
                rect.setAttribute('fill-opacity', '0.35');
            }
        });
        rect.addEventListener('click', (e) => {
            e.stopPropagation();
            focusHighlight(rect);
            showHighlightEvidence(h);
        });

        overlay.appendChild(rect);
    });
}

function literalEvidence(text, source) {
    const tokens = value => Array.from(String(value || '').matchAll(/[\p{L}\p{N}]+/gu));
    const submitted = tokens(text), matched = tokens(source);
    const pairs = new Set(matched.slice(0,-1).map((t,i) => t[0] + '\0' + matched[i+1][0]));
    const indices = new Set();
    submitted.slice(0,-1).forEach((t,i) => { if (pairs.has(t[0] + '\0' + submitted[i+1][0])) { indices.add(i); indices.add(i+1); } });
    let result = '', cursor = 0;
    submitted.forEach((token,i) => {
        result += escapeHtml(text.slice(cursor,token.index));
        result += indices.has(i) ? '<mark>' + escapeHtml(token[0]) + '</mark>' : escapeHtml(token[0]);
        cursor = token.index + token[0].length;
    });
    return result + escapeHtml(String(text || '').slice(cursor));
}
function attachPdfEvidence(report) {
    const target = document.getElementById('pdf-evidence-links');
    if (!target) return;
    target.replaceChildren();
    if (!report || !(report.file_count > 1 || report.is_combined_thesis)) return;

    const select = document.createElement('select');
    select.setAttribute('aria-label', 'أبواب وفصول الرسالة');
    select.className = 'btn-secondary';
    select.style.padding = '4px 8px';
    select.style.fontSize = '12px';
    select.style.borderRadius = '6px';
    const placeholder = new Option('الانتقال إلى فصل / جزء...', '');
    placeholder.disabled = true;
    placeholder.selected = true;
    select.append(placeholder);

    const ranges = report.file_page_ranges || [];
    (report.file_names || []).forEach((name, index) => {
        const range = ranges.find(item => item.file_index === index);
        const startP = range ? (range.offset + 1) : 1;
        const endP = range ? (range.offset + range.page_count) : '';
        const pageText = range ? (' (ص ' + startP + ' - ' + endP + ')') : '';
        select.append(new Option(name + pageText, String(startP)));
    });

    select.onchange = () => {
        const targetPage = Number(select.value);
        if (targetPage && !isNaN(targetPage)) {
            pdfView.page = targetPage;
            showReportPdfPage(true);
        }
        select.value = '';
    };
    target.append(select);
}
