/**
 * 07.01 같은 문서로 다시 처리. 주소 /mediup/cases/{ref}/reprocess.
 * 들어오는 곳: 04.11 ⑦ · 04.03 ⑨ [다시 처리](받아들여지면 이 화면으로).
 *
 * 서버: GET /api/v1/clinician/cases/{ref}/reprocess(가장 최근 재처리 요청의 상태, EVT-CLN-07.01),
 * POST .../reprocess(API-CLN-REPROCESS, 실패 화면의 [다시 처리]).
 * 처리 중에도 이전 AI 결과는 볼 수 있다. 끝나도 검토 초안과 승인본은 바뀌지 않는다.
 * 다시 들어와도 자동으로 다시 만들지 않는다.
 */

import { eul, josa, t, withLang } from '../i18n.js';
import { api } from './http.js';
import { confirmPatientFirst, handleAuthFailure } from './session.js';
import { reportedRef, reportedValue, stateView } from './states.js';
import { actionBar, button, h, metaText, notice, statusBadge } from './ui.js';
import {
    API, casePath, crumbs, openProcessing, outlineEntries, patientBar, reprocessNote, sidebar, stamp, startReprocess,
} from './case-frame.js';
import { barLine, barText } from './output.js';

const view = { ref: '', data: null, timer: 0, errorRef: null };

/** 번호 뒤 조사가 갈리는 문구: 받침이 있으면 앞 키, 없으면 뒤 키 */
function byFinal(n, withFinal, withoutFinal) {
    return t(josa(n, withFinal, withoutFinal), { n });
}

const RANGE = {
    running: 'clinician.reprocess.range_running',
    done: 'clinician.reprocess.range_done',
    failed: 'clinician.reprocess.range_failed',
};

export function mount(panel) {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    view.ref = page.caseRef;
    view.main = h('div', { class: 'cl-summary__main cl-out' });
    view.host = h('div');
    view.live = h('div', { class: 'cl-sr-only', 'aria-live': 'polite' });
    panel.replaceChildren(h('div', { class: 'cl-summary' }, view.main), view.host, view.live);
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    load(true);
}

async function load(enter) {
    if (!view.data) stateView(view.main, { kind: 'loading', title: t('clinician.reprocess.loading') });
    const result = await api(`${API}/${encodeURIComponent(view.ref)}/reprocess${enter ? '?enter=true' : ''}`);
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        if (result.status === 404 && result.error.code === 'NO_REPROCESS') {
            stateView(view.main, {
                kind: 'empty', title: t('clinician.reprocess.none'),
                actions: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.back_to_summary'), onClick: () => location.assign(casePath(view.ref, '/summary')) })],
            });
            return;
        }
        if (result.status === 404 || result.status === 410) {
            const next = new URL('/mediup/unavailable', location.href);
            if (result.error?.ref) next.searchParams.set('ref', result.error.ref);
            location.replace(withLang(next.pathname + next.search));
            return;
        }
        if (confirmPatientFirst(result, view.ref)) return;
        if (result.status === 403) { stateView(view.main, { kind: 'forbidden', title: t('clinician.reprocess.forbidden') }); return; }
        stateView(view.main, {
            kind: result.status === 0 ? 'offline' : 'error', title: t('clinician.reprocess.load_failed'), errorRef: result.error.ref,
            actions: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: () => load(false) })],
        });
        return;
    }
    const before = view.data?.state;
    view.data = result.data;
    draw();
    if (before === 'running' && view.data.state !== 'running') {
        say(view.data.state === 'done' ? doneText(view.data.next.revisionNo, view.data.base) : t('clinician.reprocess.failed_short'));
    }
    clearTimeout(view.timer);
    if (view.data.state === 'running') view.timer = setTimeout(() => load(false), 5000);
}

function duration(seconds) {
    const m = Math.floor(seconds / 60);
    const s = seconds % 60;
    return m ? t('clinician.reprocess.min_sec', { m, s }) : t('clinician.reprocess.sec', { s });
}

/** 앞 결과가 없던 건은 비교할 것이 없어 비교 문장을 뺀다 */
function doneText(n, compared) {
    if (!compared) return byFinal(n, 'clinician.reprocess.done_first', 'clinician.reprocess.done_first_ga');
    return byFinal(n, 'clinician.reprocess.done', 'clinician.reprocess.done_ga');
}

function oldVisible(n) {
    return metaText({ as: 'p', size: 14, children: byFinal(n, 'clinician.reprocess.old_visible', 'clinician.reprocess.old_visible_neun') });
}

function rangeLine(d) {
    return barLine([
        d.base ? t('clinician.reprocess.range_base', { n: d.base.revisionNo, at: stamp(d.base.at) }) : null,
        t(RANGE[d.state], { n: d.next.revisionNo }),
    ]);
}

function runningNote(d) {
    const n = d.next.revisionNo;
    return d.base
        ? t('clinician.reprocess.running_note', { n, n_eul: eul(n), m: d.base.revisionNo, at: stamp(d.base.at) })
        : t('clinician.reprocess.running_note_no_base', { n, n_eul: eul(n) });
}

function currentCard(d) {
    const b = d.base;
    return h('section', { class: 'cl-compare__card', 'aria-labelledby': 'cl-rp-current' },
        h('h2', { class: 'cl-compare__card-title', id: 'cl-rp-current' }, barText(b ? t('clinician.reprocess.current', { n: b.revisionNo }) : t('clinician.reprocess.current_none'), 'cl-compare__card-line', 'span')),
        b ? metaText({ as: 'p', size: 14, children: t('clinician.reprocess.current_docs', { n: b.included + b.excluded, m: b.included }) }) : null,
        metaText({ as: 'p', size: 14, children: t('clinician.reprocess.kept') }));
}

function nextCard(d) {
    const n = d.next.revisionNo;
    const rows = d.state === 'running'
        ? [h('h2', { class: 'cl-compare__card-title' }, t('clinician.reprocess.next_running', { n })),
            barText(t('clinician.reprocess.elapsed', { time: duration(d.elapsedSeconds) })),
            d.base ? metaText({ as: 'p', size: 14, children: t('clinician.reprocess.compare_after') }) : null]
        : [h('h2', { class: 'cl-compare__card-title' }, t('clinician.reprocess.next_done', { n })),
            d.partial ? metaText({ as: 'p', size: 14, children: t('clinician.reprocess.partial') }) : null];
    if (d.base) rows.push(oldVisible(d.base.revisionNo));
    return h('section', { class: 'cl-compare__card cl-compare__card--new', 'aria-label': t('clinician.reprocess.next_label', { n }) }, rows);
}

function draw() {
    const d = view.data;
    patientBar(d.patient);
    crumbs(d.displayNo, 'clinician.reprocess.crumb');
    sidebar({
        ref: view.ref, current: 'summary', toc: outlineEntries(d.outline), documents: d.counts.listed || null, chat: d.settings.chat,
        chatReady: d.counts.done > 0, review: d.settings.review ? (d.review || { draft: null, approval: null }) : null,
    });
    const who = d.requester.role === 'operator'
        ? t('clinician.reprocess.by_operator', { name: d.requester.name || '-' })
        : t('clinician.reprocess.by_clinician', { name: d.requester.name || '-' });
    const head = h('div', { class: 'cl-out__approval-head' },
        h('h1', { class: 'cl-review__h1' }, t('clinician.reprocess.title')),
        d.state === 'running' ? statusBadge({ tone: 'info', progress: 'running', children: t('clinician.reprocess.badge_running') }) : null);
    const parts = [h('div', { class: 'cl-out__intro' }, head, rangeLine(d))];
    if (d.state === 'running') {
        parts.push(notice({ tone: 'neutral', children: runningNote(d) }));
    } else if (d.state === 'done') {
        parts.push(notice({ tone: 'success', children: doneText(d.next.revisionNo, d.base) }));
    } else {
        parts.push(failedNotice(d));
    }
    if (d.partial && (d.partialDocuments || []).length) parts.push(partialList(d.partialDocuments));
    parts.push(barLine([`${t('clinician.reprocess.requested')}: ${who}`, stamp(d.requester.at)]));
    parts.push(h('div', { class: d.state === 'failed' ? 'cl-compare__cards cl-compare__cards--wide cl-compare__cards--one' : 'cl-compare__cards cl-compare__cards--wide' },
        currentCard(d), d.state === 'failed' ? null : nextCard(d)));
    view.main.removeAttribute('aria-busy');
    view.main.replaceChildren(h('div', { class: 'cl-summary__scroll' }, h('div', { class: 'cl-summary__text cl-out__text' }, parts)), bar(d));
}

/**
 * 실패 문구에 사유 구분(파일 문제 · 시스템 문제)과 문의번호. 문의번호는 오류 기록 API 로 받은
 * ERR- 값(Q-C49)이고, 받기 전이나 받지 못하면 사유만 보인다.
 */
function failedNotice(d) {
    const key = `07.01:${d.jobRef}`;
    // 다시 처리해 또 실패하면 작업이 다르므로 앞 문의번호를 쓰지 않는다
    if (view.errorJob !== d.jobRef) { view.errorJob = d.jobRef; view.errorRef = null; }
    if (!view.errorRef) {
        // 출처 화면은 07.01(12-16 PO). 운영콘솔은 이 화면 번호로 다시 처리 실패를 가린다
        reportedRef({ screenId: '07.01', kind: 'PROCESS_FAILED', code: d.errorCode || 'SYSTEM', jobRef: d.jobRef, key });
        reportedValue(key).then((ref) => {
            if (!ref || view.data !== d) return;
            view.errorRef = ref;
            draw();
        });
    }
    const label = t(d.cause === 'file' ? 'clinician.reprocess.cause_file' : 'clinician.reprocess.cause_system');
    const cause = view.errorRef ? t('clinician.reprocess.cause_ref', { cause: label, ref: view.errorRef }) : label;
    return notice({
        tone: 'error', urgent: true,
        children: d.base
            ? t('clinician.reprocess.failed', { cause, n: d.base.revisionNo, n_eul: eul(d.base.revisionNo) })
            : t('clinician.reprocess.failed_no_base', { cause }),
    });
}

/** 부분 완료: 처리하지 못한 문서와 환자 정보 확인 불가로 제외한 문서(파일명 없이 순서만) */
function partialList(docs) {
    return h('section', { class: 'cl-out__partial', 'aria-labelledby': 'cl-rp-partial' },
        h('h2', { class: 'cl-out__partial-title', id: 'cl-rp-partial' }, t('clinician.reprocess.partial_title')),
        h('ul', { class: 'cl-out__partial-list' }, docs.map((doc) => h('li', { dataset: { docRef: doc.docRef } },
            h('span', {}, t('clinician.summary.doc_fallback', { n: doc.position })),
            statusBadge({ tone: doc.reason === 'failed' ? 'error' : 'neutral', children: t(doc.reason === 'failed' ? 'clinician.reprocess.partial_failed' : 'clinician.reprocess.partial_unverified') })))));
}

function bar(d) {
    const first = d.state === 'done' && !d.base;
    const left = [
        first ? null : button({ variant: 'secondary', size: 'sm', label: t('clinician.action.view_previous_result'), disabled: !d.base, onClick: () => location.assign(casePath(view.ref, `/summary?revision=${d.base.revisionNo}`)) }),
        button({ variant: 'secondary', size: 'sm', label: t('clinician.summary.link.history'), onClick: (e) => openProcessing(view.host, { ref: view.ref, opener: e.currentTarget }) }),
    ].filter(Boolean);
    const right = [];
    if (d.state === 'failed') {
        // [다시 처리]: 시스템 문제일 때만(파일 문제면 숨김). 공용 판정이 막으면 보조 문구
        const rp = d.reprocess || {};
        if (rp.enabled && rp.reasonCode !== 'NOT_RETRYABLE') {
            right.push(button({
                variant: 'primary', size: 'sm', label: t('clinician.summary.reprocess'), disabled: !rp.allowed,
                onClick: (e) => startReprocess(view.ref, e.currentTarget, () => load(false)),
            }));
        }
    } else if (first) {
        right.push(button({
            variant: 'primary', size: 'sm', label: t('clinician.action.view_summary'),
            onClick: () => location.assign(casePath(view.ref, '/summary')),
        }));
    } else {
        right.push(button({
            variant: 'primary', size: 'sm', label: t('clinician.action.compare_new_result'), disabled: d.state !== 'done',
            onClick: () => location.assign(casePath(view.ref, '/compare?from=reprocess')),
        }));
    }
    const node = actionBar({ label: t('clinician.reprocess.title'), left, right });
    const note = d.state === 'failed' ? reprocessNote(d.reprocess) : null;
    if (note) node.querySelector('.action-bar__right').prepend(metaText({ size: 14, children: note }));
    return node;
}

function say(text) {
    view.live.textContent = '';
    setTimeout(() => { view.live.textContent = text; }, 50);
}
