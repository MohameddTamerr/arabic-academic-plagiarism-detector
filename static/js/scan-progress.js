/* RAASID | راصد — Live Document Review & Progressive SSE Engine
 * Clean institutional implementation: Bounded DOM, zero emojis, professional SVG icons.
 * Offline-compatible, handles page-by-page progressive inspection and live findings.
 */
(() => {
    let active = null;

    const labels = {
        document_uploaded: ['تم استلام المستند وبدء الفحص', 'Document received & accepted'],
        text_extraction: ['جارٍ استخراج نص الصفحات', 'Extracting document text'],
        ocr_processing: ['جارٍ التعرّف الضوئي على النص', 'Recognizing scanned text'],
        analysis_preparation: ['جارٍ إعداد التحليل وتجهيز الفهارس', 'Preparing analysis indexes'],
        arabic_normalization: ['جارٍ تطبيع النص العربي والمعالجة المعجمية', 'Arabic text normalization'],
        document_segmentation: ['جارٍ تقسيم المستند إلى فقرات قياسية', 'Document segmentation'],
        reference_retrieval: ['جارٍ استرجاع المراجع المرشحة للمطابقة', 'Candidate retrieval'],
        review_history_index: ['جارٍ تجهيز سجل التقارير السابقة', 'Preparing reviewed reports'],
        review_history_embeddings: ['جارٍ تجهيز متجهات التقارير السابقة', 'Embedding reviewed passages'],
        plagiarism_matching: ['جارٍ مطابقة التشابه النصي والاستلال', 'Plagiarism matching'],
        paragraph_validation: ['جارٍ التحقق من الفقرات والاستشهادات والتوثيق', 'Validating paragraphs & citations'],
        results_aggregation: ['جارٍ تجميع النتائج واحتساب النسب المعتمدة', 'Results aggregation'],
        ai_detection: ['حالة فحص الكتابة الآلية', 'AI authorship analysis status'],
        final_report_generation: ['جارٍ إصدار التقرير النهائي واعتماد البصمة', 'Final report generation']
    };

    const english = () => document.documentElement.lang && document.documentElement.lang.startsWith('en');
    const text = (ar, en) => english() ? en : ar;

    // Professional SVG icons (replacing emojis)
    const icons = {
        check: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2.5;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><polyline points="20 6 9 17 4 12"></polyline></svg>`,
        eye: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>`,
        spinner: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2.5;animation:spin 1s linear infinite;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10" stroke-opacity="0.25"></circle><path d="M12 2a10 10 0 0 1 10 10"></path></svg>`,
        clock: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10"></circle><polyline points="12 6 12 12 16 14"></polyline></svg>`,
        alert: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>`,
        doc: `<svg style="width:13px;height:13px;stroke:currentColor;stroke-width:2;display:inline-block;vertical-align:middle;" viewBox="0 0 24 24" fill="none"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><polyline points="14 2 14 8 20 8"></polyline></svg>`
    };

    function stop(hide = true) {
        if (active) {
            try { active.source.close(); } catch (_) {}
            clearInterval(active.watchdog);
            active.cancelPreview?.();
            active = null;
        }
        const panel = document.getElementById('live-review-workspace');
        if (panel && hide) panel.style.display = 'none';
        const legacy = document.getElementById('scan-live-progress');
        if (legacy && hide) legacy.hidden = true;
    }

    async function watch(jobId, onComplete, options = {}) {
        if (active?.id === jobId) return;
        stop();

        const loadingStatus = document.getElementById('report-loading-status');
        if (loadingStatus) loadingStatus.style.display = 'none';
        const detailPanel = document.getElementById('report-detail-panel');
        if (detailPanel) detailPanel.hidden = false;

        // 1. Setup Live Workspace Container
        let workspace = document.getElementById('live-review-workspace');
        if (!workspace) {
            workspace = document.createElement('section');
            workspace.id = 'live-review-workspace';
            workspace.className = 'live-workspace-container';
            workspace.style.cssText = 'display:flex; gap:20px; align-items:flex-start; margin:16px 0 24px; direction:rtl; width:100%;';

            workspace.innerHTML = `
                <!-- RIGHT PANEL: Live Document Viewer -->
                <div id="live-right-panel" class="live-right-panel" style="flex:1.15; min-width:0; background:#ffffff; border:1px solid var(--border-color); border-radius:10px; overflow:hidden; box-shadow:0 1px 3px rgba(15,23,42,0.05);">
                    <div style="display:flex; justify-content:space-between; align-items:center; padding:10px 16px; background:var(--primary-navy); color:#ffffff; flex-wrap:wrap; gap:8px;">
                        <div style="display:flex; align-items:center; gap:8px;">
                            ${icons.doc}
                            <span style="font-size:13.5px; font-weight:800; color:#ffffff;">${text('معاينة المستند أثناء الفحص', 'Original document preview')}</span>
                            <select id="live-pdf-component" class="btn-secondary" aria-label="ملفات الرسالة" hidden></select>
                        </div>
                        <div style="display:flex; align-items:center; gap:6px; flex-wrap:wrap;">
                            <button id="live-pdf-prev" class="btn-secondary" style="background:rgba(255,255,255,0.12); color:#ffffff; border:1px solid rgba(255,255,255,0.25); padding:3px 9px; font-size:12px;" onclick="ScanProgress.changePage(-1)" title="الصفحة السابقة"><svg class="interface-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m9 18 6-6-6-6"/></svg> السابق</button>
                            <div style="display:inline-flex; align-items:center; gap:4px; background:rgba(0,0,0,0.3); padding:2px 8px; border-radius:4px; border:1px solid rgba(255,255,255,0.2);">
                                <span style="font-size:11.5px; color:#cbd5e1;">صفحة</span>
                                <input id="live-pdf-number" type="number" min="1" value="1" style="width:44px; background:transparent; border:none; color:#ffffff; font-weight:700; text-align:center; font-size:12px; outline:none;" onchange="ScanProgress.jumpToPage(this.value)">
                                <span id="live-pdf-total" style="font-size:11.5px; color:#cbd5e1;">/ 1</span>
                            </div>
                            <button id="live-pdf-next" class="btn-secondary" style="background:rgba(255,255,255,0.12); color:#ffffff; border:1px solid rgba(255,255,255,0.25); padding:3px 9px; font-size:12px;" onclick="ScanProgress.changePage(1)" title="الصفحة التالية">التالي <svg class="interface-icon" aria-hidden="true" viewBox="0 0 24 24"><path d="m15 18-6-6 6-6"/></svg></button>
                            <div style="width:1px; height:16px; background:rgba(255,255,255,0.2); margin:0 3px;"></div>
                            <button class="btn-secondary" style="background:rgba(255,255,255,0.12); color:#ffffff; border:1px solid rgba(255,255,255,0.25); padding:3px 7px; font-size:12px;" onclick="ScanProgress.zoom(-0.15)" title="تصغير">-</button>
                            <button class="btn-secondary" style="background:rgba(255,255,255,0.12); color:#ffffff; border:1px solid rgba(255,255,255,0.25); padding:3px 7px; font-size:12px;" onclick="ScanProgress.zoom(0.15)" title="تكبير">+</button>
                            <button class="btn-secondary" style="background:rgba(255,255,255,0.12); color:#ffffff; border:1px solid rgba(255,255,255,0.25); padding:3px 8px; font-size:11.5px;" onclick="ScanProgress.fitWidth()" title="ملاءمة العرض">ملاءمة</button>
                        </div>
                    </div>

                    <!-- PDF Viewer Stage for Live Review -->
                    <div style="position:relative; background:#334155; min-height:540px; max-height:820px; overflow:auto; display:flex; align-items:flex-start; direction:ltr; padding:16px;" id="live-pdf-stage">
                        <div style="position:relative; flex:0 0 auto; max-width:100%; margin:0 auto;">
                            <img id="live-pdf-image" alt="معاينة صفحة المستند" style="display:block; max-width:100%; background:#ffffff; box-shadow:0 8px 24px rgba(0,0,0,0.35); border-radius:2px;">
                            <div id="live-pdf-highlights-overlay" style="position:absolute; top:0; left:0; width:100%; height:100%; pointer-events:none;"></div>
                        </div>
                        <div id="live-pdf-page-state" dir="rtl" style="position:absolute; inset:0; background:rgba(15,23,42,0.6); display:none; align-items:center; justify-content:center; flex-direction:column; gap:10px; color:#ffffff; z-index:10;">
                            <div class="spinner-institutional" style="width:28px; height:28px; border:3px solid rgba(255,255,255,0.2); border-top-color:#38bdf8; border-radius:50%; animation:spin 0.8s linear infinite;"></div>
                            <span id="live-pdf-page-state-text" style="font-size:13px; font-weight:700;">جارٍ تحميل الصفحة...</span>
                        </div>
                    </div>
                </div>

                <!-- LEFT PANEL: Live Analysis Results & Page-by-Page Status -->
                <div id="live-left-panel" class="live-left-panel" style="flex:0.85; min-width:0; display:flex; flex-direction:column; gap:14px;">
                    <!-- Status & Overall Progress Card -->
                    <div class="card" style="padding:16px; margin-bottom:0; border:1px solid var(--border-color); border-radius:10px; background:#ffffff;">
                        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; flex-wrap:wrap; gap:8px;">
                            <div style="display:flex; align-items:center; gap:8px;">
                                <span id="live-status-indicator" style="display:inline-flex; align-items:center; gap:6px; background:#e0f2fe; color:#0369a1; padding:4px 10px; border-radius:99px; font-size:12px; font-weight:800; border:1px solid #bae6fd;">
                                    ${icons.spinner}
                                    <span id="live-status-text">${text('جارٍ تحليل المستند...', 'Analyzing document...')}</span>
                                </span>
                            </div>
                            <span id="live-overall-pct" style="font-size:18px; font-weight:900; color:var(--primary-navy);">بانتظار القياس</span>
                        </div>
                        <div style="margin-bottom:8px;">
                            <div style="height:7px; background:#e2e8f0; border-radius:99px; overflow:hidden;">
                                <div id="live-progress-bar" style="height:100%; width:0%; background:linear-gradient(90deg, #0284c7, #0f2b5c); transition:width 0.4s ease; border-radius:99px;"></div>
                            </div>
                        </div>
                        <div style="display:flex; justify-content:space-between; font-size:11.5px; color:#64748b; margin-top:6px;">
                            <span id="live-stage-name">${text('جارٍ التحضير وبدء الفحص...', 'Preparing analysis...')}</span>
                            <span id="live-page-counts">${text('بانتظار بيانات الفحص', 'Waiting for scan data')}</span>
                        </div>
                    </div>

                    <!-- Live AI Research Status Card -->
                    <div id="live-ai-card" class="card" style="padding:14px; margin-bottom:0; border:1px solid #e9d5ff; border-radius:10px; background:#faf5ff; display:none;">
                        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
                            <div style="display:flex; align-items:center; gap:6px;">
                                <svg style="width:14px;height:14px;stroke:#7e22ce;stroke-width:2;" viewBox="0 0 24 24" fill="none"><path d="M10 2v7.31L4.69 18.5A2 2 0 0 0 6.4 21.5h11.2a2 2 0 0 0 1.71-3L14 9.31V2"></path></svg>
                                <span style="font-size:12.5px; font-weight:800; color:#581c87;">${text('التحليل التجريبي للكتابة بالذكاء الاصطناعي', 'AI Authorship Analysis — Experimental')}</span>
                            </div>
                            <span id="live-ai-badge" style="font-size:10.5px; font-weight:800; background:#ede9fe; color:#6d28d9; padding:2px 8px; border-radius:99px;">${text('جارٍ التحضير', 'Preparing')}</span>
                        </div>
                        <p id="live-ai-desc" style="font-size:11.5px; color:#6b21a8; margin:0 0 6px; line-height:1.4;">${text('في انتظار اكتمال الفحص النصي لبدء التحليل التجريبي للفقرات...', 'Waiting for text scan before experimental AI analysis...')}</p>
                        <div id="live-ai-verdict-box" style="display:none; font-size:12px; font-weight:700; color:#581c87; background:#ffffff; border:1px solid #e9d5ff; border-radius:6px; padding:6px 10px;"></div>
                    </div>

                    <!-- Page-by-Page Status Card -->
                    <div class="card" style="padding:16px; margin-bottom:0; border:1px solid var(--border-color); border-radius:10px; background:#ffffff;">
                        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
                            <h4 style="margin:0; font-size:13.5px; font-weight:800; color:var(--primary-navy);">${text('حالة الصفحات والمراجعة المباشرة', 'Page-by-Page Review Status')}</h4>
                            <span id="live-pages-summary-badge" style="font-size:11px; font-weight:700; color:#475569; background:#f1f5f9; padding:2px 8px; border-radius:6px;">0 صفحة</span>
                        </div>
                        <p style="font-size:11.5px; color:#64748b; margin:0 0 10px; line-height:1.5;">${text('يمكنك استعراض أي صفحة أصبحت متاحة فوراً أثناء استمرار التحليل في الخلفية.', 'Inspect available pages immediately while analysis continues in the background.')}</p>
                        <div id="live-pages-list" style="max-height:190px; overflow-y:auto; display:flex; flex-direction:column; gap:5px; padding-left:4px; scrollbar-width:thin;">
                            <!-- Page status items will be rendered here -->
                        </div>
                    </div>

                    <!-- Live Paragraph Findings Stream -->
                    <div class="card" style="padding:16px; margin-bottom:0; border:1px solid var(--border-color); border-radius:10px; background:#ffffff;">
                        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:8px;">
                            <h4 style="margin:0; font-size:13.5px; font-weight:800; color:var(--primary-navy);">${text('الفقرات المتشابهة المكتشفة لحظياً', 'Real-Time Similarity Findings')}</h4>
                            <span id="live-findings-count-badge" style="font-size:11px; font-weight:700; color:#0369a1; background:#e0f2fe; padding:2px 8px; border-radius:6px;">0 فقرة</span>
                        </div>
                        <p style="font-size:11px; color:#64748b; margin:0 0 8px;">${text('تظهر الفقرات بعد التحقق الأكاديمي. النسبة الرسمية النهائية تعتمد بعد اكتمال الفحص الشامل.', 'Findings appear after validation. Official score finalizes upon completion.')}</p>
                        <div id="live-findings-stream" style="max-height:220px; overflow-y:auto; display:flex; flex-direction:column; gap:6px; scrollbar-width:thin;">
                            <div style="font-size:12px; color:#94a3b8; text-align:center; padding:18px 10px;">${text('في انتظار اكتمال مطابقة الفقرات الأولى...', 'Waiting for first validated paragraphs...')}</div>
                        </div>
                    </div>
                </div>
            `;

            const detailPanel = document.getElementById('report-detail-panel');
            if (detailPanel) {
                detailPanel.parentNode.insertBefore(workspace, detailPanel);
            } else {
                document.body.appendChild(workspace);
            }
        }

        workspace.style.display = 'flex';

        document.getElementById('live-overall-pct').textContent = text('بانتظار القياس', 'Waiting for progress');
        document.getElementById('live-progress-bar').style.width = '0%';
        document.getElementById('live-stage-name').textContent = text('جارٍ تجهيز المستند', 'Preparing document');
        document.getElementById('live-status-text').textContent = text('جارٍ الفحص', 'Analysis in progress');
        document.getElementById('live-page-counts').textContent = '';
        document.getElementById('live-findings-count-badge').textContent = text('0 فقرة', '0 paragraphs');
        document.getElementById('live-findings-stream').replaceChildren();
        document.getElementById('live-pdf-image').removeAttribute('src');
        document.getElementById('live-pdf-number').value = 1;
        document.getElementById('live-pdf-total').textContent = '';
        document.getElementById('live-pdf-prev').disabled = true;
        document.getElementById('live-pdf-next').disabled = true;

        const aiCardInit = document.getElementById('live-ai-card');
        if (aiCardInit) {
            aiCardInit.style.display = (options.aiRequested || window.isAiResearchEnabled) ? 'block' : 'none';
        }

        // Connect Document Viewer controls
        const img = document.getElementById('live-pdf-image');
        const numInput = document.getElementById('live-pdf-number');
        const totalSpan = document.getElementById('live-pdf-total');
        const prevBtn = document.getElementById('live-pdf-prev');
        const nextBtn = document.getElementById('live-pdf-next');
        const statusText = document.getElementById('live-status-text');
        const statusIndicator = document.getElementById('live-status-indicator');
        const progressBar = document.getElementById('live-progress-bar');
        const overallPct = document.getElementById('live-overall-pct');
        const stageName = document.getElementById('live-stage-name');
        const pageCounts = document.getElementById('live-page-counts');
        const pagesList = document.getElementById('live-pages-list');
        const pagesSummaryBadge = document.getElementById('live-pages-summary-badge');
        const findingsStream = document.getElementById('live-findings-stream');
        const findingsBadge = document.getElementById('live-findings-count-badge');

        // Internal State tracking
        const state = {
            id: jobId,
            pageCount: 0,
            scale: 1,
            cancelPreview: () => cancelPdfImage(img),
            currentPage: 1,
            files: options.files || [],
            part: 0,
            extracted: new Map(),
            paragraphPages: new Set(),
            findingsCount: 0,
            lastId: 0,
            attempt: null,
            lastMessage: Date.now(),
            watchdog: null
        };
        active = state;

        function updatePageListUI() {
            if (!pagesList) return;
            const total = state.pageCount;
            if (pagesSummaryBadge) pagesSummaryBadge.textContent = `${total} صفحة`;

            let html = '';
            const first = Math.max(1, Math.min(state.currentPage - 3, total - 6));
            for (let p = first; p <= Math.min(total, first + 6); p++) {
                const extraction = state.extracted.get(state.part);
                const pageExtracted = extraction && (p <= extraction.through || extraction.outOfOrder.has(p));
                const pState = state.analysisCompleted ? 'completed'
                    : state.paragraphPages.has(state.part + ':' + p) ? 'processing'
                    : pageExtracted ? 'review_available' : 'waiting';
                const isCurrent = (p === state.currentPage);

                let badgeColor = '#64748b';
                let badgeBg = '#f1f5f9';
                let label = text('في الانتظار', 'Waiting');
                let icon = icons.clock;

                if (pState === 'completed') {
                    badgeColor = '#059669'; badgeBg = '#ecfdf5'; label = text('اكتمل الفحص', 'Completed'); icon = icons.check;
                } else if (pState === 'review_available') {
                    badgeColor = '#0284c7'; badgeBg = '#e0f2fe'; label = text('اكتملت قراءة الصفحة', 'Page extracted'); icon = icons.eye;
                } else if (pState === 'processing') {
                    badgeColor = '#0f766e'; badgeBg = '#ccfbf1'; label = text('نتائج الفقرات متاحة', 'Paragraph results available'); icon = icons.spinner;
                } else if (pState === 'extracting') {
                    badgeColor = '#d97706'; badgeBg = '#fef3c7'; label = text('جارٍ الاستخراج', 'Extracting'); icon = icons.spinner;
                } else if (pState === 'failed') {
                    badgeColor = '#dc2626'; badgeBg = '#fee2e2'; label = text('تعذّر', 'Failed'); icon = icons.alert;
                }

                html += `
                    <div onclick="window.ScanProgress.jumpToPage(${p})" style="display:flex; justify-content:space-between; align-items:center; padding:6px 10px; border-radius:6px; cursor:pointer; background:${isCurrent ? '#f0f9ff' : '#ffffff'}; border:1px solid ${isCurrent ? '#38bdf8' : '#e2e8f0'}; transition:all 0.15s ease;">
                        <span style="font-size:12px; font-weight:${isCurrent ? '800' : '600'}; color:${isCurrent ? '#0369a1' : 'var(--primary-navy)'};">
                            ${text(`الصفحة ${p} من ${total}`, `Page ${p} of ${total}`)}
                        </span>
                        <span style="display:inline-flex; align-items:center; gap:4px; font-size:11px; font-weight:700; color:${badgeColor}; background:${badgeBg}; padding:2px 8px; border-radius:4px;">
                            ${icon}
                            <span>${label}</span>
                        </span>
                    </div>
                `;
            }
            pagesList.innerHTML = html;
        }

        const base = '/api/pdf/task/' + encodeURIComponent(jobId);
        const pageState = document.getElementById('live-pdf-page-state');
        const pageStateText = document.getElementById('live-pdf-page-state-text');
        const component = document.getElementById('live-pdf-component');
        component.replaceChildren(...state.files.map((name, index) => new Option(name, index)));
        component.hidden = state.files.length < 2;
        component.style.display = component.hidden ? 'none' : '';
        component.onchange = () => jumpToPartPage(Number(component.value), 1);
        const fileQuery = () => state.files.length > 1 ? '?file_index=' + state.part : '';
        pageState.style.display = 'flex';
        pageStateText.textContent = text('جارٍ تجهيز المعاينة...', 'Preparing preview...');
        async function loadTaskPage(pageNumber) {
            if (active !== state || !state.pageCount) return;
            const part = state.part;
            const page = Math.max(1, Math.min(state.pageCount, Math.trunc(Number(pageNumber)) || 1));
            state.currentPage = page;
            numInput.value = page;
            prevBtn.disabled = page <= 1;
            nextBtn.disabled = page >= state.pageCount;
            pageState.style.display = 'flex';
            pageStateText.textContent = text('جارٍ تحميل الصفحة...', 'Loading page...');
            updatePageListUI();
            try {
                const ready = await displayPdfImage(img, base, fileQuery(), page, state.pageCount);
                if (ready && active === state && part === state.part && page === state.currentPage) pageState.style.display = 'none';
            } catch (_) {
                if (active === state && part === state.part && page === state.currentPage) {
                    pageStateText.textContent = text('تعذّر عرض الصفحة. أعد اختيارها.', 'Could not display page. Select it again.');
                }
            }
        }

        window.ScanProgress.jumpToPage = loadTaskPage;
        window.ScanProgress.changePage = delta => loadTaskPage(state.currentPage + delta);
        function setScale(scale) {
            state.scale = Math.max(.25, Math.min(3, scale));
            img.style.maxWidth = 'none';
            img.style.width = (img.naturalWidth * state.scale) + 'px';
        }
        window.ScanProgress.zoom = delta => { if (img.naturalWidth) setScale(state.scale + delta); };
        window.ScanProgress.fitWidth = () => {
            if (img.naturalWidth) setScale((document.getElementById('live-pdf-stage').clientWidth - 32) / img.naturalWidth);
        };

        let checkingPreview = null;
        async function discoverPreview(page = 1) {
            if (checkingPreview === state.part || state.pageCount || active !== state) return;
            const part = state.part;
            const query = fileQuery();
            checkingPreview = part;
            try {
                const response = await fetch(base + '/info' + (query ? query + '&' : '?') + 'count_only=1');
                if (!response.ok || active !== state || part !== state.part) {
                    if (response && response.status === 404 && !state.pageCount && active === state) {
                        const spinner = pageState.querySelector('.spinner-institutional');
                        if (spinner) spinner.style.display = 'none';
                        pageStateText.textContent = text('المعاينة المرئية غير متاحة لهذا المدخل؛ ستتاح النتائج فور اكتمال الفحص.', 'Visual preview unavailable for this input; results appear upon completion.');
                    }
                    return;
                }
                const info = await response.json();
                if (active !== state || part !== state.part) return;
                const spinner = pageState.querySelector('.spinner-institutional');
                if (spinner) spinner.style.display = 'block';
                state.pageCount = info.page_count;
                totalSpan.textContent = text('من ' + info.page_count, 'of ' + info.page_count);
                loadTaskPage(page);
            } catch (_) {
                // Preview availability is independent of the analysis stream.
            } finally {
                if (checkingPreview === part) checkingPreview = null;
            }
        }
        function jumpToPartPage(part, page) {
            if (state.part === part) return loadTaskPage(page);
            cancelPdfImage(img);
            state.part = part;
            component.value = part;
            state.pageCount = 0;
            pageState.style.display = 'flex';
            discoverPreview(page);
        }
        window.ScanProgress.jumpToPartPage = jumpToPartPage;
        updatePageListUI();
        discoverPreview();

        // 2. Open SSE Connection
        const source = new EventSource(`/api/tasks/${encodeURIComponent(jobId)}/events`);
        state.source = source;

        source.onmessage = async (message) => {
            if (active !== state) return;
            state.lastMessage = Date.now();

            let event;
            try { event = JSON.parse(message.data); } catch (_) { return; }

            if (event.type === 'job_started') {
                if (state.attempt !== event.attempt) {
                    state.attempt = event.attempt;
                    state.lastId = 0;
                    state.findingsCount = 0;
                    state.extracted.clear();
                    state.paragraphPages.clear();
                    if (findingsStream) findingsStream.replaceChildren();
                }
            } else if (event.type === 'progress' || event.type === 'stage_changed') {
                const labelPair = labels[event.stage];
                const stageLabel = labelPair ? labelPair[english() ? 1 : 0] : (event.stage_label || event.stage);
                if (stageName) stageName.textContent = stageLabel;

                if (typeof event.percentage === 'number') {
                    const pct = Math.min(100, Math.max(0, Math.round(event.percentage)));
                    progressBar.style.width = pct + '%';
                    overallPct.textContent = pct + '%';
                } else {
                    overallPct.textContent = text('قيد التنفيذ', 'In progress');
                    progressBar.style.width = '0%';
                }
                if (event.unit === 'pages' && Number.isInteger(event.total)) {
                    const part = event.file_index ?? 0;
                    state.extracted.set(part, {
                        through: event.completed_through ?? 0,
                        outOfOrder: new Set(event.completed_out_of_order || [])
                    });
                    const completed = event.completed || 0;
                    pageCounts.textContent = text(
                        `قراءة الصفحات: ${completed} من ${event.total}`,
                        `Extracted pages: ${completed} of ${event.total}`
                    );
                    updatePageListUI();
                    discoverPreview();
                } else if (Number.isInteger(event.total)) {
                    pageCounts.textContent = text(
                        `فقرات المرحلة: ${event.completed || 0} من ${event.total}`,
                        `Stage paragraphs: ${event.completed || 0} of ${event.total}`
                    );
                } else {
                    pageCounts.textContent = '';
                }
            } else if (event.type === 'paragraph_result' && event.paragraph_id > state.lastId) {
                state.lastId = event.paragraph_id;
                state.findingsCount++;
                if (findingsBadge) findingsBadge.textContent = `${state.findingsCount} فقرة`;

                const part = Number.isInteger(event.file_index) ? event.file_index : 0;
                const page = Number.isInteger(event.page_number) ? event.page_number : 0;
                if (page > 0) {
                    state.paragraphPages.add(part + ':' + page);
                    updatePageListUI();
                }

                if (findingsStream) {
                    if (findingsStream.children.length === 1 && findingsStream.firstElementChild.textContent.includes('في انتظار')) {
                        findingsStream.replaceChildren();
                    }

                    const row = document.createElement('div');
                    row.className = 'live-finding-card';
                    row.style.cssText = 'background:#f8fafc; border:1px solid #e2e8f0; border-radius:6px; padding:7px 10px; font-size:12px; display:flex; justify-content:space-between; align-items:center; gap:8px;';

                    const score = Math.round((event.similarity_score || 0) * 100);
                    const isBib = event.is_bibliography || event.classification === 'suppressed';
                    let badgeBg = score > 40 ? '#fee2e2' : '#fef3c7';
                    let badgeColor = score > 40 ? '#b91c1c' : '#b45309';

                    if (isBib) {
                        badgeBg = '#f1f5f9';
                        badgeColor = '#64748b';
                    }

                    const pageLabel = page ? `<a href="javascript:void(0)" onclick="window.ScanProgress.jumpToPartPage(${part}, ${page})" style="color:#0284c7; text-decoration:underline; font-weight:700;">صفحة ${event.page_number}</a>` : '';

                    row.innerHTML = `
                        <div style="display:flex; align-items:center; gap:6px;">
                            <span style="font-weight:700; color:var(--primary-navy);">فقرة ${event.paragraph_id}</span>
                            ${pageLabel}
                        </div>
                        <div style="display:flex; align-items:center; gap:6px;">
                            <span style="background:${badgeBg}; color:${badgeColor}; font-weight:800; padding:2px 7px; border-radius:4px; font-size:11px;">
                                ${isBib ? text('مستبعد (مراجع)', 'Excluded (Bib)') : `${score}% تشابه`}
                            </span>
                        </div>
                    `;

                    findingsStream.appendChild(row);
                    if (findingsStream.children.length > 120) {
                        findingsStream.firstElementChild.remove();
                    }
                }
            } else if (event.type === 'ai_research_progress') {
                const aiCard = document.getElementById('live-ai-card');
                const aiBadge = document.getElementById('live-ai-badge');
                const aiDesc = document.getElementById('live-ai-desc');
                if (aiCard) aiCard.style.display = 'block';
                if (aiBadge) {
                    aiBadge.textContent = text('جارٍ التحليل', 'Analyzing');
                    aiBadge.style.background = '#ede9fe';
                    aiBadge.style.color = '#6d28d9';
                }
                if (aiDesc) aiDesc.textContent = event.stage_label || text('جارٍ فحص فقرات المستند بالنموذج الهجين التجريبي...', 'Analyzing paragraphs with experimental hybrid model...');
            } else if (event.type === 'ai_research_result') {
                const aiCard = document.getElementById('live-ai-card');
                const aiBadge = document.getElementById('live-ai-badge');
                const aiDesc = document.getElementById('live-ai-desc');
                const aiVerdictBox = document.getElementById('live-ai-verdict-box');
                if (aiCard) aiCard.style.display = 'block';
                if (event.status === 'completed') {
                    if (aiBadge) aiBadge.textContent = text('اكتمل التحليل التجريبي', 'Experimental analysis completed');
                    if (aiDesc) aiDesc.textContent = text('تظهر تفاصيل الفقرات في التقرير.', 'Paragraph assessments appear in the report.');
                    if (aiVerdictBox) aiVerdictBox.style.display = 'none';
                } else {
                    if (aiBadge) {
                        aiBadge.textContent = text('تعذر التحليل', 'Failed');
                        aiBadge.style.background = '#fee2e2';
                        aiBadge.style.color = '#991b1b';
                    }
                    if (aiDesc) aiDesc.textContent = event.error || text('تعذر إتمام التحليل التجريبي للذكاء الاصطناعي.', 'AI analysis failed.');
                }
            } else if (event.type.startsWith('analysis_')) {
                source.close();
                clearInterval(state.watchdog);

                if (event.type === 'analysis_completed') {
                    if (statusText) statusText.textContent = text('اكتمل التحليل بنجاح', 'Analysis completed');
                    if (statusIndicator) {
                        statusIndicator.style.background = '#ecfdf5';
                        statusIndicator.style.color = '#059669';
                        statusIndicator.style.borderColor = '#a7f3d0';
                        statusIndicator.innerHTML = `${icons.check} <span>${text('اكتمل التحليل', 'Analysis completed')}</span>`;
                    }
                    if (progressBar) progressBar.style.width = '100%';
                    if (overallPct) overallPct.textContent = '100%';

                    // Mark all pages completed
                    state.analysisCompleted = true;
                    updatePageListUI();

                    try {
                        const response = await fetch(`/api/tasks/${encodeURIComponent(jobId)}`);
                        if (!response.ok) throw new Error(text('تعذر تحميل التقرير', 'Unable to load report'));
                        const task = await response.json();
                        if (active !== state) return;
                        if (!task.result) throw new Error(text('التقرير غير متاح', 'Report unavailable'));

                        if (typeof onComplete === 'function') {
                            onComplete(task.result);
                        }
                    } catch (err) {
                        if (statusText) statusText.textContent = err.message;
                    }
                } else {
                    if (statusIndicator) {
                        statusIndicator.style.background = '#fee2e2';
                        statusIndicator.style.color = '#dc2626';
                        statusIndicator.style.borderColor = '#fca5a5';
                        statusIndicator.innerHTML = `${icons.alert} <span>${text('تعذّر إتمام الفحص', 'Scan failed')}</span>`;
                    }
                    if (stageName) stageName.textContent = (event.error || event.status || 'فشل التحليل');
                }
            }
        };

        // Watchdog for reconnect resilience
        state.watchdog = setInterval(async () => {
            discoverPreview();
            if (Date.now() - state.lastMessage < 12000 || active !== state) return;
            if (stageName) stageName.textContent = text('جارٍ إعادة الاتصال بالخادم...', 'Reconnecting...');
            try {
                const response = await fetch(`/api/tasks/${encodeURIComponent(jobId)}`);
                if ([401, 403, 404].includes(response.status)) {
                    stop(false);
                    if (stageName) stageName.textContent = text('تعذّر الوصول لمهمة الفحص. يرجى التحقق من الجلسة.', 'Cannot access scan task.');
                }
            } catch (_) {}
        }, 5000);
    }

    window.ScanProgress = { watch, stop, jumpToPage: () => {} };
    window.addEventListener('beforeunload', () => stop());
})();
