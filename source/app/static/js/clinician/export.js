/**
 * 08.02 승인본 파일 만들기 · 08.03 다운로드(08.02 안의 상태, 주소 그대로).
 * 주소 /mediup/cases/{ref}/export?seq=n. 들어오는 곳: 06.07 ⑥ [인쇄 또는 파일 저장].
 *
 * 서버: GET .../approval/{seq}/export(화면 값 + 내가 만든 가장 최근 작업, EVT-CLN-08.02),
 * POST .../exports(API-CLN-EXPORT-JOBS, 같은 requestId 는 같은 작업), GET .../exports/{job}(상태),
 * GET .../exports/{job}/download(다운로드마다 권한 · 만료 재검사, EXPORT_DOWNLOAD).
 * 생성 중에 다른 화면으로 가도 작업은 계속된다. 돌아오면 그 작업의 상태를 보인다([제안]).
 * 다운로드 성공은 EMR 반영이 아니다(반영 표시 기능 없음, D-C2-12).
 */

import { t, withLang } from '../i18n.js';
import { api, headers, requestId } from './http.js';
import { handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { actionBar, button, h, icon, metaText, notice, statusBadge } from './ui.js';
import { API, named, stamp } from './case-frame.js';
import {
    approvalBox, approvalPath, barLine, currentSeq, failed, field, frame, pageRef, previewPane, purposeBody, purposeField, purposeMissing,
    scopeField,
} from './output.js';

const view = {
    ref: '', seq: null, data: null, scope: null, purpose: { purpose: null, other: '' },
    text: '', preview: 'loading', job: null, phase: 'form', startedAt: 0, timer: 0, asked: 0, error: null, scopeCheck: false,
};
const TITLES = { off: 'clinician.export.off', forbidden: 'clinician.export.forbidden', failed: 'clinician.export.load_failed' };

export async function mount(panel) {
    const { ref, seq } = pageRef();
    view.ref = ref;
    view.main = h('div', { class: 'cl-summary__main cl-out' });
    view.pane = h('aside', { class: 'cl-source cl-out__pane', id: 'export-preview', 'aria-label': t('clinician.export.preview') });
    view.live = h('div', { class: 'cl-sr-only', 'aria-live': 'polite' });
    panel.replaceChildren(h('div', { class: 'cl-summary cl-summary--pane' }, view.main, view.pane), view.live);
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    view.seq = seq || await currentSeq(view.ref);
    if (view.seq === null) return;
    load();
}

function base() {
    return `${API}/${encodeURIComponent(view.ref)}/approval/${view.seq || 0}`;
}

async function load() {
    view.pane.hidden = true;
    stateView(view.main, { kind: 'loading', title: t('clinician.export.loading') });
    const result = await api(`${base()}/export?enter=true`);
    const retry = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: load });
    if (failed(view.main, result, { titleKey: TITLES, retry })) return;
    view.data = result.data;
    adopt(result.data.job);
    draw();
    preview();
    if (view.phase === 'making') poll();
}

/** 작업 상태 → 화면 상태. pending = 생성 중(08.02 B), ready · expired = 08.03, failed = 08.02 C */
function adopt(job) {
    view.job = job;
    if (!job) { view.phase = 'form'; return; }
    // 그 파일을 만들 때 고른 목적. '기타'의 글은 서버에 남지 않아 다시 적는다
    if (job.purpose && !view.purpose.purpose) view.purpose.purpose = job.purpose;
    // 다시 들어와도 그 파일에 담은 범위로 미리보기를 보인다(절 하나로 만든 파일을 전체로 보이지 않는다)
    if (job.sections) view.scope = job.sections.length === 1 && view.data.sections.length > 1 ? job.sections[0] : null;
    if (job.state === 'pending') {
        view.phase = 'making';
        view.startedAt = Date.parse(job.createdAt) || Date.now();
    } else if (job.state === 'ready' || job.state === 'expired') {
        view.phase = 'file';
    } else {
        view.phase = 'failed';
    }
}

async function preview() {
    // 늦게 온 앞 범위의 답이 뒤 범위의 미리보기를 덮지 않게 마지막 요청만 쓴다
    const asked = ++view.asked;
    view.preview = 'loading';
    drawPane();
    const result = await api(`${base()}/export/preview`, { method: 'POST', body: { sections: view.scope ? [view.scope] : null } });
    if (asked !== view.asked) return;
    if (handleAuthFailure(result)) return;
    view.preview = result.ok ? 'ready' : 'failed';
    view.text = result.ok ? result.data.text : '';
    drawPane();
}

function drawPane() {
    view.pane.hidden = false;
    previewPane(view.pane, {
        titleKey: 'clinician.export.preview', state: view.preview, text: view.text, seq: view.seq,
        footKey: view.phase === 'file' ? 'clinician.export.pane_foot_file' : 'clinician.export.pane_foot',
        retry: button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: preview }),
        info: view.job?.pages ? `${view.job.format} ${t('clinician.export.pages', { n: view.job.pages })}` : null,
    });
}

function elapsed() {
    return Math.max(0, Math.round((Date.now() - view.startedAt) / 1000));
}

function statusNotice() {
    if (view.phase === 'making') {
        return notice({ tone: 'progress', heading: t('clinician.export.making_title'), children: t('clinician.export.making', { n: elapsed() }) });
    }
    if (view.phase === 'failed') {
        return notice({ tone: 'error', urgent: true, heading: t('clinician.export.failed_title'), children: t('clinician.export.failed_text') });
    }
    if (view.phase === 'file' && view.job.state === 'expired') {
        return notice({ tone: 'warning', heading: t('clinician.export.expired_title'), children: t('clinician.export.expired') });
    }
    if (view.phase === 'file') {
        return notice({ tone: 'success', heading: t('clinician.export.ready_title'), children: t('clinician.export.ready') });
    }
    return null;
}

function fileCard() {
    const job = view.job;
    const expired = job.state === 'expired';
    // 'PDF | 2쪽 | {시각} 생성', 만료되면 '| 링크 만료'. 쪽 수는 서버가 셀 수 있을 때만
    const parts = [job.format, job.pages ? t('clinician.export.pages', { n: job.pages }) : null, t('clinician.export.created', { at: stamp(job.createdAt) })].filter(Boolean);
    if (expired) parts.push(t('clinician.export.link_expired'));
    const info = barLine(parts, 'cl-out__file-info');
    return h('section', { class: 'cl-out__file', 'aria-label': t('clinician.export.file') },
        h('div', { class: 'cl-out__file-head' },
            icon('file-text'),
            h('span', { class: 'cl-out__file-name' }, job.fileName),
            statusBadge({ tone: expired ? 'neutral' : 'success', children: t(expired ? 'clinician.export.badge_expired' : 'clinician.export.badge_ready') })),
        info);
}

function draw() {
    const data = view.data;
    frame(view.ref, data, 'clinician.export.crumb');
    const fileMode = view.phase === 'file';
    const body = [
        h('div', { class: 'cl-out__intro' },
            h('h1', { class: 'cl-review__h1' }, t(fileMode ? 'clinician.export.file_title' : 'clinician.export.title')),
            h('p', { class: 'cl-out__lead' }, t(fileMode ? 'clinician.export.file_lead' : 'clinician.export.lead'))),
        view.error,
        statusNotice(),
        approvalBox(data.approval, t(fileMode ? 'clinician.export.made_from' : 'clinician.export.approved_only')),
    ];
    if (fileMode) {
        body.push(fileCard());
    } else {
        const locked = view.phase === 'making';
        const fields = h('div', { class: 'cl-out__fields' },
            scopeField(data.sections, view.scope, (value) => { view.scope = value; view.scopeCheck = false; preview(); drawBar(); }),
            formatField(),
            purposeField(data.purpose, data.purposes, view.purpose, 'clinician.export.purpose', drawBar));
        if (locked) for (const control of fields.querySelectorAll('select, input')) control.disabled = true;
        body.push(fields);
        if (view.scopeCheck) body.push(scopePanel());
    }
    view.bar = h('div');
    view.main.removeAttribute('aria-busy');
    view.main.replaceChildren(
        h('div', { class: 'cl-summary__scroll' }, h('div', { class: 'cl-summary__text cl-out__text cl-out__text--form' }, body)),
        view.bar);
    drawBar();
    drawPane();
}

/** ③ 파일 형식: 실제 지원하고 병원이 허용한 형식만(지금은 PDF 한 가지, C-16) */
function formatField() {
    const select = h('select', { class: 'cl-out__select' });
    for (const format of view.data.formats) select.append(h('option', { value: format }, format));
    return field(t('clinician.export.format'), select);
}

/** ⑨ [범위 확인]: 승인 버전, 고른 범위, 출처 표기 */
function scopePanel() {
    const picked = view.scope ? view.data.sections.findIndex((s) => s.sectionId === view.scope) : -1;
    const scope = picked < 0
        ? t('clinician.output.scope_all', { n: view.data.sections.length })
        : `${view.data.sections[picked].number || picked + 1}. ${named(view.data.sections[picked].title)}`;
    return h('section', { class: 'cl-out__check', 'aria-label': t('clinician.export.scope_check') },
        h('p', {}, t('clinician.export.scope_version', { n: view.seq })),
        h('p', {}, t('clinician.export.scope_range', { scope })),
        h('p', {}, t('clinician.export.scope_source')));
}

function drawBar() {
    if (!view.bar) return;
    let bar;
    if (view.phase === 'file') {
        const expired = view.job.state === 'expired';
        bar = actionBar({
            label: t('clinician.export.file_title'),
            right: [
                button({ variant: 'secondary', size: 'sm', label: t('clinician.action.back_to_approval'), onClick: () => location.assign(approvalPath(view.ref, view.seq)) }),
                expired
                    ? button({ variant: 'primary', size: 'sm', label: t('clinician.action.make_file_again'), onClick: () => { view.job = null; view.phase = 'form'; draw(); } })
                    : button({ variant: 'primary', size: 'sm', label: t('clinician.action.download_file'), busy: view.busy, onClick: download }),
            ],
        });
        bar.querySelector('.action-bar__left').append(metaText({ size: 14, children: t('clinician.output.not_emr') }));
    } else {
        // 만드는 중에는 고른 값이 이미 서버에 있다. 다시 들어와 목적 칸이 비어 보여도 고르라고 하지 않는다
        const making = view.phase === 'making';
        const missing = !making && purposeMissing(view.data.purpose, view.purpose);
        bar = actionBar({
            label: t('clinician.export.title'),
            right: [
                button({ variant: 'secondary', size: 'sm', label: t('clinician.action.cancel'), onClick: () => location.assign(approvalPath(view.ref, view.seq)) }),
                button({
                    variant: 'secondary', size: 'sm', label: t('clinician.action.check_scope'), expanded: view.scopeCheck,
                    onClick: () => { view.scopeCheck = !view.scopeCheck; draw(); },
                }),
                button({
                    variant: 'primary', size: 'sm', label: t(view.phase === 'failed' ? 'clinician.action.retry' : 'clinician.action.make_file'),
                    disabled: missing, busy: making, onClick: make,
                }),
            ],
        });
        bar.querySelector('.action-bar__left').append(metaText({ size: 14, children: missing ? t('clinician.output.purpose_needed') : t('clinician.output.not_emr') }));
    }
    view.bar.replaceWith(bar);
    view.bar = bar;
}

/** ⑧ [파일 만들기]. 누른 한 번은 requestId 하나(다시 보내도 작업 하나) */
async function make() {
    if (view.phase === 'making') return;
    view.error = null;
    view.request = requestId();
    view.phase = 'making';
    view.startedAt = Date.now();
    draw();
    const result = await api(`${base()}/exports`, {
        method: 'POST',
        body: { requestId: view.request, format: 'PDF', sections: view.scope ? [view.scope] : null, ...purposeBody(view.data.purpose, view.purpose) },
    });
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        // 권한 · 병원 설정이 바뀐 것은 다시 눌러도 같으므로 실패(화면 C)와 따로 알린다
        const denied = result.status === 403;
        view.phase = denied ? 'form' : 'failed';
        view.error = denied ? notice({ tone: 'error', urgent: true, children: t('clinician.export.denied') }) : null;
        draw();
        return;
    }
    adopt(result.data);
    draw();
    if (view.phase === 'making') poll();
}

/** 생성 중: 걸린 시간만 보인다. 2초마다 상태를 읽는다 */
function poll() {
    clearTimeout(view.timer);
    view.timer = setTimeout(async () => {
        if (view.phase !== 'making' || !view.job) return;
        const result = await api(`${base()}/exports/${encodeURIComponent(view.job.jobId)}`);
        if (handleAuthFailure(result)) return;
        if (result.ok) adopt(result.data);
        if (view.phase === 'making') {
            const text = view.main.querySelector('.notice--progress .notice__text');
            if (text) text.textContent = t('clinician.export.making', { n: elapsed() });
            poll();
            return;
        }
        draw();
        say(t(view.phase === 'file' ? 'clinician.export.ready_title' : 'clinician.export.make_failed'));
    }, 2000);
}

/** ⑥ [파일 다운로드]: 요청마다 서버가 권한과 만료를 다시 본다. 실패하면 상태를 다시 읽는다 */
async function download() {
    view.busy = true;
    drawBar();
    let response = null;
    try {
        response = await fetch(`${base()}/exports/${encodeURIComponent(view.job.jobId)}/download`, {
            headers: headers(), cache: 'no-store', credentials: 'same-origin',
        });
    } catch {
        response = null;
    }
    view.busy = false;
    if (response && response.ok) {
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const link = h('a', { href: url, download: view.job.fileName, hidden: true });
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
        drawBar();
        return;
    }
    if (response && response.status === 410) {
        view.job = { ...view.job, state: 'expired' };
        draw();
        return;
    }
    if (response && (response.status === 401 || response.status === 403)) {
        const result = { ok: false, status: response.status, error: await response.json().then((d) => d.error || {}).catch(() => ({})) };
        if (handleAuthFailure(result)) return;
    }
    view.error = notice({ tone: 'error', urgent: true, children: t('clinician.export.download_failed') });
    draw();
}

function say(text) {
    view.live.textContent = '';
    setTimeout(() => { view.live.textContent = text; }, 50);
}
