/**
 * 02.05 화면 B · B-1 · C 삭제 요청된 환자 문서. 이 건을 이전에 연 사용자, 담당 의료진, 접수 계정에게만
 * 404 대신 보인다(서버 판단: GET /api/v1/deletion-notices/{ref}). 그 밖은 화면 A(/mediup/unavailable).
 * 요청자 역할과 일시만 보이고 환자 이름과 본문은 없다.
 * B: 다른 사용자가 요청 → [복구 요청]. B-1: 내가 7일 안 → [삭제 요청 취소]. C: 복구 요청 반려 → [사유 보기].
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { ROLE_SUBJECT_KEYS, restoreDialog, stamp } from './cases.js';
import { actionBar, button, h, notice, openDialog } from './ui.js';

const NOTICES = '/api/v1/deletion-notices';
const V2 = '/api/v1/cases';

function fullStamp(iso) {
    const format = new Intl.DateTimeFormat('en-CA', {
        timeZone: 'Asia/Seoul', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    });
    const p = {};
    for (const part of format.formatToParts(new Date(iso))) p[part.type] = part.value;
    return { date: `${p.year}-${p.month}-${p.day}`, time: `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute}` };
}

function openCases(variant) {
    // 왼쪽 묶음의 나가는 버튼만 글자 앞 chevron-left 16px. 오른쪽 끝 주 버튼에는 붙이지 않는다(00.10, 12-18 PO)
    const exit = variant === 'secondary' ? { icon: 'chevron-left', iconSize: 16 } : {};
    return button({ variant, size: 'sm', ...exit, label: t('clinician.action.open_cases'), onClick: () => location.assign(withLang('/mediup/cases')) });
}

export function mount(panel) {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    const ref = page.caseRef;
    const root = h('div', { class: 'cl-deleted' });
    panel.replaceChildren(root);
    if (!ref) { location.replace(withLang('/mediup/unavailable')); return; }
    stateView(root, { kind: 'loading', title: t('clinician.deleted.loading') });
    load(root, ref);
}

async function load(root, ref) {
    const result = await api(`${NOTICES}/${encodeURIComponent(ref)}`);
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        // 존재를 드러내지 않는다: 권한 없음 · 없음 · 삭제 완료는 모두 화면 A
        const next = new URL('/mediup/unavailable', location.href);
        if (result.error.ref) next.searchParams.set('ref', result.error.ref);
        location.replace(withLang(next.pathname + next.search));
        return;
    }
    const data = result.data;
    if (data.phase === 'restored') { location.replace(withLang('/mediup/cases')); return; }
    draw(root, ref, data);
}

function draw(root, ref, data) {
    root.removeAttribute('aria-busy');
    const when = fullStamp(data.requestedAt);
    const role = t(ROLE_SUBJECT_KEYS[data.requestedRole] || ROLE_SUBJECT_KEYS.clinician);
    let banner;
    const right = [];
    const left = [];
    if (data.phase === 'kept') {
        banner = notice({ tone: 'neutral', heading: t('clinician.deleted.kept'), children: t('clinician.deleted.kept_text', { role, date: when.date }) });
        right.push(button({ variant: 'secondary', size: 'sm', label: t('clinician.action.view_reason'), onClick: () => reason(ref, data) }));
        right.push(openCases('primary'));
    } else if (data.phase === 'pending') {
        banner = notice({ tone: 'info', heading: t('clinician.deleted.pending'), children: t('clinician.deleted.pending_text') });
        right.push(openCases('primary'));
    } else if (data.canCancel) {
        banner = notice({ tone: 'warning', children: t('clinician.deleted.mine', { at: when.time }) });
        left.push(openCases('secondary'));
        right.push(button({ variant: 'primary', size: 'sm', label: t('clinician.action.cancel_delete_request'), onClick: () => cancel(ref, data) }));
    } else {
        banner = notice({ tone: 'warning', children: t('clinician.deleted.other', { role, at: when.time }) });
        left.push(openCases('secondary'));
        if (data.canRequest) {
            right.push(button({ variant: 'primary', size: 'sm', label: t('clinician.action.request_restore'), onClick: () => restoreDialog({ caseRef: ref }, () => load(root, ref)) }));
        }
    }
    const parts = [h('h1', { class: 'cl-deleted__title' }, t('clinician.deleted.title')), banner];
    if (data.phase === 'deleted') parts.push(h('p', { class: 'cl-deleted__hidden' }, t('clinician.deleted.hidden')));
    root.replaceChildren(
        h('div', { class: 'cl-deleted__body' }, ...parts),
        actionBar({ label: t('clinician.deleted.title'), left, right }),
    );
}

async function reason(ref, data) {
    const result = await api(`${NOTICES}/${encodeURIComponent(ref)}/decision?requestNo=${data.requestNo}&phase=kept`);
    if (handleAuthFailure(result) || !result.ok) return;
    const close = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.close') });
    openDialog({
        title: t('clinician.cases.reason_dialog.restore_rejected'),
        body: [
            h('dl', { class: 'cl-dialog__facts' },
                h('div', {}, h('dt', {}, t('clinician.cases.reason_dialog.handled')), h('dd', {}, t('clinician.cases.reason_dialog.by_policy', { at: stamp(result.data.decisionAt) })))),
            h('div', { class: 'cl-dialog__box' }, h('p', { class: 'cl-dialog__box-title' }, t('clinician.cases.reason_dialog.reason')), h('p', {}, result.data.decisionReason || '')),
        ],
        cancel: close,
    });
}

function cancel(ref) {
    const ok = button({ variant: 'primary', size: 'sm', label: t('clinician.action.cancel_delete_request') });
    const back = button({ variant: 'secondary', size: 'sm', label: t('clinician.cases.confirm.keep') });
    const message = h('p', { class: 'field__error', role: 'alert', hidden: true });
    const { close } = openDialog({
        title: t('clinician.cases.confirm.cancel_delete'),
        body: [h('p', { class: 'cl-dialog__text' }, t('clinician.cases.confirm.cancel_delete_text')), message],
        cancel: back,
        primary: ok,
    });
    ok.addEventListener('click', async () => {
        ok.disabled = true;
        const result = await api(`${V2}/${encodeURIComponent(ref)}/deletion-request/cancellation`, { method: 'POST' });
        if (handleAuthFailure(result)) return;
        if (!result.ok) { ok.disabled = false; message.textContent = t('clinician.cases.action_failed'); message.hidden = false; return; }
        close();
        // ⑨ 취소 뒤 03.01
        location.assign(withLang('/mediup/cases'));
    });
}
