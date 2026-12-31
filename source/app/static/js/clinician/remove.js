/**
 * 03.05 접수 건 삭제 · 재접수. 주소의 mode 로 모드를 고른다(/mediup/cases/{ref}/delete[?mode=reintake]).
 * from=mismatch 는 03.04 에서 들어온 것: 삭제 사유 WRONG_PATIENT, 재접수 사유 PATIENT_MISMATCH.
 * 문서 표는 파일 · 쪽 수 · 처리 결과만 싣는다(03.03 의 이름 · 생년월일 열은 쓰지 않음).
 *
 * 서버: GET /api/v1/clinician/cases/{ref}/removal,
 * 삭제 요청은 의료진 POST /api/v1/cases/{ref}/deletion-request, 문서접수 POST /api/v1/intake-receipts/{ref}/deletion-request.
 */

import { eul, t, withLang } from '../i18n.js';
import { api } from './http.js';
import { handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { actionBar, button, h, notice, openDialog, statusBadge } from './ui.js';
import { intakeHome } from './receipts.js';
import { caseCrumb } from './patient.js';

const API = '/api/v1/clinician/cases';
const RESULT_KEYS = {
    match: 'clinician.remove.result.match', mismatch: 'clinician.remove.result.mismatch',
    unverifiable: 'clinician.remove.result.unverifiable', failed: 'clinician.remove.result.failed',
};
const RESULT_TONES = { match: 'success', mismatch: 'error', unverifiable: 'neutral', failed: 'error' };
const view = {};

function no(value) {
    return String(value).padStart(3, '0');
}

function stamp(iso) {
    const format = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    const p = {};
    for (const part of format.formatToParts(new Date(iso))) p[part.type] = part.value;
    return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

export function mount(panel) {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    view.ref = page.caseRef;
    view.reintake = new URLSearchParams(location.search).get('mode') === 'reintake';
    // 03.04 환자 혼입 차단에서 들어왔는지. 사유는 대조 상태가 아니라 들어온 경로로 정한다(12-22 PO)
    view.mismatch = new URLSearchParams(location.search).get('from') === 'mismatch';
    view.root = h('div', { class: 'cl-remove' });
    panel.replaceChildren(view.root);
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    load();
}

function home() {
    return view.data?.staff ? '/mediup/intake' : '/mediup/cases';
}

function back() {
    // ⑥ [취소] → 출발 화면. 바로 들어왔으면 목록
    if (history.length > 1 && document.referrer.startsWith(location.origin)) { history.back(); return; }
    location.assign(withLang(home()));
}

async function load() {
    stateView(view.root, { kind: 'loading', title: t('clinician.remove.loading') });
    const result = await api(`${API}/${encodeURIComponent(view.ref)}/removal`);
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        if (result.status === 404 || result.status === 403) {
            const next = new URL('/mediup/unavailable', location.href);
            if (result.error.ref) next.searchParams.set('ref', result.error.ref);
            location.replace(withLang(next.pathname + next.search));
            return;
        }
        stateView(view.root, {
            kind: result.status === 0 ? 'offline' : 'error', title: t('clinician.remove.load_failed'), errorRef: result.error.ref,
            actions: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: load })],
        });
        return;
    }
    view.data = result.data;
    if (view.data.staff) intakeHome();
    caseCrumb(view.data.displayNo, { staff: view.data.staff });
    view.choice = view.choice || 'keep';
    draw();
}

function table() {
    const dash = t('clinician.intake.note.empty');
    return h('div', { class: 'cl-cases__list' }, h('table', { class: 'cl-cases__table cl-remove__files' },
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t('clinician.remove.col.file')),
            h('th', { scope: 'col' }, t('clinician.remove.col.pages')),
            h('th', { scope: 'col' }, t('clinician.remove.col.result')))),
        h('tbody', {}, ...view.data.documents.map((doc) => h('tr', {},
            h('td', {}, doc.fileName || dash),
            h('td', {}, doc.pages ? t('clinician.remove.pages', { n: doc.pages }) : dash),
            h('td', {}, doc.result ? statusBadge({ tone: RESULT_TONES[doc.result], children: t(RESULT_KEYS[doc.result]) }) : dash))))));
}

function reintakeHref() {
    const d = view.data;
    const params = new URLSearchParams({
        replaces: d.caseRef,
        reason: view.mismatch ? 'PATIENT_MISMATCH' : 'DOCUMENTS_CHANGED',
        replacesNo: no(d.displayNo),
    });
    if (view.reintake && view.choice === 'delete') params.set('deleteReplaced', '1');
    return withLang(`/mediup/cases/new?${params}`);
}

function reintakeButton(variant) {
    const limited = !view.data.newIntake.allowed;
    return button({
        variant, size: 'sm', label: t('clinician.reason.reintake'), disabled: limited,
        onClick: () => (view.reintake && view.choice === 'delete' ? confirmSchedule() : location.assign(reintakeHref())),
    });
}

function draw(message) {
    const d = view.data;
    const limited = !d.newIntake.allowed;
    const label = t(view.reintake ? 'clinician.remove.title_reintake' : 'clinician.remove.title_delete', { no: no(d.displayNo) });
    const body = [h('div', { class: 'cl-patient__head' },
        h('h1', { class: 'cl-remove__title' }, label),
        view.reintake ? h('p', { class: 'cl-remove__lead' }, t('clinician.remove.reintake_lead')) : null)];
    if (view.reintake) {
        body.push(table(), h('p', { class: 'cl-remove__note' }, t('clinician.remove.no_append')));
        body.push(choiceGroup());
    } else {
        const parts = [t('clinician.remove.target_value', { no: no(d.displayNo), count: d.documents.length })];
        if (d.result) parts.push(t('clinician.remove.target_result', { rev: d.result.no, at: stamp(d.result.at) }));
        body.push(
            h('dl', { class: 'cl-remove__target' }, h('dt', {}, t('clinician.remove.target')), h('dd', {}, parts.join(', '))),
            notice({ tone: 'warning', children: t('clinician.remove.warning') }),
            table(),
        );
    }
    if (message) body.push(message);
    if (limited) body.push(h('p', { class: 'cl-remove__note cl-remove__note--end' }, t('clinician.reason.no_new')));
    const cancel = button({ variant: 'secondary', size: 'sm', label: t('clinician.remove.cancel'), onClick: back });
    const bar = view.reintake
        ? { left: [], right: [cancel, reintakeButton('primary')] }
        : {
            left: [cancel],
            right: [reintakeButton('secondary'), ...(d.canDelete ? [button({ variant: 'danger', size: 'sm', label: t('clinician.remove.request'), onClick: confirmDelete })] : [])],
        };
    view.root.replaceChildren(h('div', { class: 'cl-remove__body' }, ...body), actionBar({ label, ...bar }));
}

function choiceGroup() {
    const d = view.data;
    const radio = (value, disabled) => {
        const input = h('input', { type: 'radio', name: 'cl-remove-choice', value, id: `cl-remove-${value}` });
        input.checked = view.choice === value;
        input.disabled = disabled;
        input.addEventListener('change', () => { view.choice = value; });
        return input;
    };
    const items = [
        h('label', { class: 'cl-remove__choice', for: 'cl-remove-keep' }, radio('keep', false), h('span', {}, t('clinician.remove.keep'))),
    ];
    // 기존 접수 삭제 요청은 접수한 계정과 담당 의료진만(03.05, 12-15 PO). 담당 교수 범위로만 보는
    // 전공의 · 진료지원(alsoDelete 거짓)에게는 칸과 권장 안내를 숨긴다. 문서접수는 ⑪ 대로 막힌 칸과 안내
    if (d.alsoDelete || d.staff) {
        items.push(h('label', { class: 'cl-remove__choice', for: 'cl-remove-delete' }, radio('delete', !d.alsoDelete),
            h('span', {}, t('clinician.remove.also_delete'),
                h('span', { class: 'cl-remove__hint' }, t('clinician.remove.also_delete_hint', { no: no(d.displayNo) })))));
    }
    if (!d.alsoDelete && d.staff) items.push(h('p', { class: 'cl-remove__note' }, t('clinician.remove.staff_confirmed')));
    if (d.identity === 'blocked' && (d.alsoDelete || d.staff)) items.push(h('p', { class: 'cl-remove__note' }, t('clinician.remove.recommend')));
    return h('fieldset', { class: 'cl-remove__group' },
        h('legend', { class: 'cl-remove__subtitle' }, t('clinician.remove.keep_title', { no: no(d.displayNo) })),
        ...items);
}

function confirmSchedule() {
    const ok = button({ variant: 'primary', size: 'sm', label: t('clinician.reason.reintake') });
    const keep = button({ variant: 'secondary', size: 'sm', label: t('clinician.remove.confirm_keep') });
    const text = h('p', { class: 'cl-dialog__text' }, t('clinician.remove.confirm_schedule', { no: no(view.data.displayNo) }));
    const { close } = openDialog({ title: t('clinician.remove.also_delete'), body: [text], cancel: keep, primary: ok });
    ok.addEventListener('click', () => { close(); location.assign(reintakeHref()); });
}

function reasonCode() {
    // 03.05 에는 사유 선택이 없다. 03.04 환자 혼입 차단에서 들어오면 환자 혼입, 그 밖은
    // 잘못 올린 접수. 처리가 모두 실패해도 대조 상태는 blocked 라 상태로 고르지 않는다
    return view.mismatch ? 'WRONG_PATIENT' : 'WRONG_UPLOAD';
}

function confirmDelete() {
    const ok = button({ variant: 'danger', size: 'sm', label: t('clinician.remove.request') });
    const keep = button({ variant: 'secondary', size: 'sm', label: t('clinician.remove.confirm_keep') });
    const text = h('p', { class: 'cl-dialog__text' }, t('clinician.remove.confirm', { no: no(view.data.displayNo), no_eul: eul(view.data.displayNo) }));
    const { close } = openDialog({ title: t('clinician.remove.request'), body: [text], cancel: keep, primary: ok });
    ok.addEventListener('click', async () => {
        ok.disabled = true;
        close();
        await sendDelete();
    });
}

async function sendDelete() {
    const ref = encodeURIComponent(view.ref);
    const path = view.data.staff ? `/api/v1/clinician/intake/cases/${ref}/deletion-request` : `/api/v1/cases/${ref}/deletion-request`;
    const result = await api(path, { method: 'POST', body: { reasonCode: reasonCode() } });
    if (handleAuthFailure(result)) return;
    if (result.ok) { done(); return; }
    if (result.status === 0) {
        // 응답 유실: 성공을 추정하지 않고 처리 상태를 다시 읽는다. 같은 요청은 서버가 200 으로 돌려준다
        draw(h('div', { class: 'cl-remove__lost' },
            notice({ tone: 'error', children: t('clinician.remove.lost') }),
            h('div', { class: 'cl-remove__lost-actions' },
                button({ variant: 'secondary', size: 'sm', label: t('clinician.remove.check_status'), onClick: checkStatus }),
                button({ variant: 'secondary', size: 'sm', label: t('clinician.remove.open_cases'), onClick: () => location.assign(withLang(home())) }))));
        return;
    }
    draw(notice({ tone: 'error', children: t('clinician.remove.failed') }));
}

async function checkStatus() {
    const result = await api(`${API}/${encodeURIComponent(view.ref)}/removal`);
    if (handleAuthFailure(result)) return;
    // 삭제 요청이 서버에 남았으면 이 건은 더 열리지 않는다(404)
    if (result.status === 404) { done(); return; }
    if (result.ok) { view.data = result.data; draw(notice({ tone: 'error', children: t('clinician.remove.failed') })); return; }
    draw(notice({ tone: 'error', children: t('clinician.remove.lost') }));
}

function done() {
    // Q-C40: 요청 즉시 이 건은 닫힌다. 의료진은 03.01, 문서접수는 03.02b 에서 완료 알림을 본다
    location.assign(withLang(`${home()}?done=delete_requested`));
}
