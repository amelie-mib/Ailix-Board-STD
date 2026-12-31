/**
 * 08.01 인쇄 범위와 목적 확인. 주소 /mediup/cases/{ref}/print?seq=n(전체 화면, 뒤로 = [취소]).
 * 들어오는 곳: 06.07 ⑥ [인쇄 또는 파일 저장].
 *
 * 서버: GET /api/v1/clinician/cases/{ref}/approval/{seq}/print(화면 값, EVT-CLN-08.01),
 * POST 같은 주소 { action: preview | print }(API-CLN-PRINT). preview 는 글만, print 는
 * PRINT(목적 · 범위 · 버전, 본문 없음)를 남긴 뒤 브라우저 인쇄를 연다. 브라우저 인쇄 실행은
 * 종이 출력 완료가 아니다. 인쇄 뒤에는 06.07 로 돌아간다([제안]).
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { actionBar, button, h, metaText, notice } from './ui.js';
import { API } from './case-frame.js';
import {
    approvalBox, approvalPath, currentSeq, failed, frame, pageRef, previewPane, purposeBody, purposeField, purposeMissing,
    scopeField, sheet,
} from './output.js';

const view = { ref: '', seq: null, data: null, scope: null, purpose: { purpose: null, other: '' }, text: '', preview: 'loading', asked: 0 };
const TITLES = { off: 'clinician.print.off', forbidden: 'clinician.print.forbidden', failed: 'clinician.print.load_failed' };

export async function mount(panel) {
    const { ref, seq } = pageRef();
    view.ref = ref;
    view.main = h('div', { class: 'cl-summary__main cl-out' });
    view.pane = h('aside', { class: 'cl-source cl-out__pane', id: 'print-preview', 'aria-label': t('clinician.print.preview') });
    view.sheet = h('div', { class: 'cl-print-sheet', 'aria-hidden': 'true' });
    panel.replaceChildren(h('div', { class: 'cl-summary cl-summary--pane' }, view.main, view.pane), view.sheet);
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    view.seq = seq || await currentSeq(view.ref);
    if (view.seq === null) return;
    load();
}

function base() {
    return `${API}/${encodeURIComponent(view.ref)}/approval/${view.seq || 0}/print`;
}

async function load() {
    view.pane.hidden = true;
    stateView(view.main, { kind: 'loading', title: t('clinician.print.loading') });
    const result = await api(`${base()}?enter=true`);
    const retry = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: load });
    if (failed(view.main, result, { titleKey: TITLES, retry })) return;
    view.data = result.data;
    draw();
    preview();
}

async function preview() {
    // 범위를 잇달아 바꾸면 늦게 온 앞 답이 뒤 범위의 미리보기를 덮지 않게 마지막 요청만 쓴다
    const asked = ++view.asked;
    view.preview = 'loading';
    drawPane();
    drawBar();
    const result = await api(base(), { method: 'POST', body: { action: 'preview', sections: view.scope ? [view.scope] : null } });
    if (asked !== view.asked) return;
    if (handleAuthFailure(result)) return;
    view.preview = result.ok ? 'ready' : 'failed';
    view.text = result.ok ? result.data.text : '';
    drawPane();
    drawBar();
}

function drawPane() {
    view.pane.hidden = false;
    previewPane(view.pane, {
        titleKey: 'clinician.print.preview', state: view.preview, text: view.text, seq: view.seq,
        footKey: 'clinician.print.pane_foot',
        retry: button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: preview }),
    });
}

function draw() {
    const data = view.data;
    frame(view.ref, data, 'clinician.action.print');
    const fields = h('div', { class: 'cl-out__fields' },
        scopeField(data.sections, view.scope, (value) => { view.scope = value; preview(); }),
        purposeField(data.purpose, data.purposes, view.purpose, 'clinician.print.purpose', drawBar));
    view.error = h('div');
    view.bar = h('div');
    view.main.removeAttribute('aria-busy');
    view.main.replaceChildren(
        h('div', { class: 'cl-summary__scroll' }, h('div', { class: 'cl-summary__text cl-out__text cl-out__text--form' },
            h('div', { class: 'cl-out__intro' },
                h('h1', { class: 'cl-review__h1' }, t('clinician.print.title')),
                h('p', { class: 'cl-out__lead' }, t('clinician.print.lead'))),
            view.error,
            approvalBox(data.approval, t('clinician.print.header_note')),
            fields)),
        view.bar);
    drawBar();
}

function drawBar() {
    if (!view.bar) return;
    const missing = purposeMissing(view.data.purpose, view.purpose);
    const bar = actionBar({
        label: t('clinician.print.title'),
        right: [
            button({ variant: 'secondary', size: 'sm', label: t('clinician.action.cancel'), onClick: cancel }),
            button({ variant: 'primary', size: 'sm', label: t('clinician.action.print'), disabled: missing || view.preview !== 'ready', busy: view.busy, onClick: print }),
        ],
    });
    // [인쇄]를 누를 수 없는 까닭을 먼저 보인다. 누를 수 있으면 상시 안내
    const note = t(missing ? 'clinician.output.purpose_needed'
        : view.preview === 'ready' ? 'clinician.output.not_emr' : 'clinician.print.preview_needed');
    bar.querySelector('.action-bar__left').append(metaText({ size: 14, children: note }));
    view.bar.replaceWith(bar);
    view.bar = bar;
}

/** ⑨ [취소]: 출력 기록을 만들지 않고 06.07 로 */
function cancel() {
    location.assign(approvalPath(view.ref, view.seq));
}

async function print() {
    if (view.busy) return;
    view.busy = true;
    drawBar();
    const result = await api(base(), {
        method: 'POST',
        body: { action: 'print', sections: view.scope ? [view.scope] : null, ...purposeBody(view.data.purpose, view.purpose) },
    });
    view.busy = false;
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        view.error.replaceChildren(notice({ tone: 'error', urgent: true, children: t(result.status === 403 ? 'clinician.print.denied' : 'clinician.print.failed') }));
        drawBar();
        return;
    }
    // 인쇄용 사본: 화면에서는 숨기고 인쇄할 때만 보인다(@media print)
    // 12-16 PO 3: 모든 쪽 머리에 환자 이름 | 생년월일 | 등록번호(있을 때만). thead 는 쪽마다 되풀이된다
    view.sheet.replaceChildren(h('table', { class: 'cl-print-pages' },
        h('thead', {}, h('tr', {}, h('td', { class: 'cl-print-running' }, result.data.patient || ''))),
        h('tbody', {}, h('tr', {}, h('td', {}, sheet(result.data.text, view.seq))))));
    window.print();
    location.assign(approvalPath(view.ref, view.seq));
}
