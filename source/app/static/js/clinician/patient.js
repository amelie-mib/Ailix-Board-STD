/**
 * 03.03 추출된 환자 정보 확인 · 03.04 식별 불가 · 환자 혼입 차단. 주소로 모드를 고른다
 * (/mediup/cases/{ref}/identity · /reason). 원문 본문과 썸네일은 싣지 않고 출처는 파일명과 쪽뿐이다.
 *
 * 서버: v2.0 GET /api/v1/cases/{ref}/identity · POST .../identity-checks(attest · report_mismatch),
 * GET /api/v1/cases/{ref}, GET · POST /api/v1/clinician/cases/{ref}/registration[/clear].
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { handleAuthFailure } from './session.js';
import { listFailed, stateView } from './states.js';
import { actionBar, button, h, icon, iconButton, metaText, notice, openDialog, statusBadge } from './ui.js';
import { intakeHome } from './receipts.js';

const V2 = '/api/v1/cases';
const API = '/api/v1/clinician/cases';
const ROUTE_KEYS = {
    direct: 'clinician.patient.reg_route.direct', scan: 'clinician.patient.reg_route.scan', export: 'clinician.patient.reg_route.export',
};
const view = {};

function no(value) {
    return String(value).padStart(3, '0');
}

function shortStamp(iso) {
    const format = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    const p = {};
    for (const part of format.formatToParts(new Date(iso))) p[part.type] = part.value;
    return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

function shortDate(iso) {
    return iso ? iso.slice(5, 10) : '';
}

/** 경로 줄 가운데에 '문서 접수 {no}'를 끼운다. 누르면 그 접수 건의 04.01(12-21 PO). 04.01 을 못 여는 문서접수 역할은 글자만 */
export function caseCrumb(displayNo, { staff = false } = {}) {
    const list = document.querySelector('#cl-crumbs ol');
    const last = list?.lastElementChild;
    if (!list || !last || list.querySelector('[data-case-crumb]')) return;
    const sep = h('li', { class: 'cl-crumbs__sep', 'aria-hidden': 'true' }, icon('chevron-right'));
    const ref = JSON.parse(document.getElementById('cl-page')?.textContent || '{}').caseRef;
    const label = t('clinician.patient.crumb_case', { no: no(displayNo) });
    const item = h('li', { dataset: { caseCrumb: '1' } }, ref && !staff
        ? h('a', { href: withLang(`/mediup/cases/${encodeURIComponent(ref)}/summary`) }, label)
        : h('span', {}, label));
    // [처음, ›, 지금] → [처음, ›, 문서 접수 {no}, ›, 지금]
    list.insertBefore(item, last);
    list.insertBefore(sep, last);
}

export function mount(panel) {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    view.ref = page.caseRef;
    view.mode = page.mode;
    view.root = h('div', { class: 'cl-patient' });
    panel.replaceChildren(view.root);
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    load();
}

function unavailable(result) {
    const next = new URL('/mediup/unavailable', location.href);
    if (result?.error?.ref) next.searchParams.set('ref', result.error.ref);
    location.replace(withLang(next.pathname + next.search));
}

async function load() {
    stateView(view.root, { kind: 'loading', title: t('clinician.patient.loading') });
    const ref = encodeURIComponent(view.ref);
    const setup = await api('/api/v1/clinician/intake/setup');
    if (handleAuthFailure(setup)) return;
    view.staff = setup.ok && setup.data.role === 'INTAKE';
    view.limited = setup.ok && !setup.data.newIntake.allowed;
    if (view.staff) {
        intakeHome();
        // 문서접수는 03.03 이 없다. 자기 접수 건의 03.04 만 연다
        if (view.mode !== 'reason') { location.replace(withLang('/mediup/intake')); return; }
    }
    const identity = await api(view.staff ? `/api/v1/clinician/intake/cases/${ref}/identity` : `${V2}/${ref}/identity`);
    if (handleAuthFailure(identity)) return;
    if (!identity.ok) {
        if (view.staff && identity.error.code === 'NOT_BLOCKED') { location.replace(withLang('/mediup/intake')); return; }
        if (identity.error.code === 'IDENTITY_PENDING' || identity.error.code === 'CASE_NOT_SEALED') { drawPending(); return; }
        if (identity.status === 403 && identity.error.code === 'ROLE_CHECK_DISABLED') { location.replace(withLang('/mediup/cases')); return; }
        if (identity.status === 404 || identity.status === 403) { unavailable(identity); return; }
        listFailed(view.root, { code: identity.error?.code, key: '03.03', retry: load });
        return;
    }
    view.data = identity.data;
    caseCrumb(view.data.displayNo, { staff: view.staff });
    const docs = view.data.documents;
    const allFailed = docs.length > 0 && docs.every((d) => d.state === 'failed');
    // 모든 파일이 처리 실패면 대조할 파일이 없어 04.11
    if (allFailed) { location.replace(withLang(`/mediup/cases/${ref}/failures`)); return; }
    if (view.data.status === 'blocked' && view.mode !== 'reason') { location.replace(withLang(`/mediup/cases/${ref}/reason`)); return; }
    if (view.data.status !== 'blocked' && view.mode === 'reason') { location.replace(withLang(`/mediup/cases/${ref}/identity`)); return; }
    if (view.data.status === 'confirmed' && view.mode !== 'reason') { openResult(); return; }
    if (!view.staff) {
        const reg = await api(`${API}/${ref}/registration`);
        if (handleAuthFailure(reg)) return;
        view.registration = reg.ok ? reg.data : null;
    }
    view.auto = view.staff ? Boolean(view.data.auto) : Boolean(view.registration && view.registration.route !== 'direct');
    if (view.mode === 'reason') { drawReason(); return; }
    drawCheck();
}

function caseBar(found) {
    return h('div', { class: 'cl-patient__bar' },
        h('span', { class: 'cl-patient__bar-no' }, t('clinician.patient.crumb_case', { no: no(view.data?.displayNo ?? '') })),
        found ? h('span', { class: 'cl-patient__bar-state' }, t('clinician.patient.bar_found')) : null,
        statusBadge({ tone: 'neutral', children: t('clinician.patient.bar_before') }));
}

function drawPending() {
    view.root.replaceChildren(
        h('div', { class: 'cl-patient__body' },
            h('h1', { class: 'cl-patient__title' }, t('clinician.patient.title')),
            notice({ tone: 'info', children: t('clinician.patient.pending') })),
        actionBar({
            label: t('clinician.patient.title'),
            left: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.open_cases'), onClick: () => location.assign(withLang('/mediup/cases')) })],
            right: [button({ variant: 'primary', size: 'sm', label: t('clinician.patient.view_progress'), onClick: () => location.assign(withLang(`/mediup/cases/${encodeURIComponent(view.ref)}/progress`)) })],
        }),
    );
}

function source(doc) {
    if (!doc) return '';
    return doc.page ? t('clinician.patient.source', { file: doc.fileName, page: doc.page }) : t('clinician.patient.source_file', { file: doc.fileName });
}

function box(label, value, ...rest) {
    return h('div', { class: 'cl-patient__box' },
        h('p', { class: 'cl-patient__box-label' }, label),
        value ? h('p', { class: 'cl-patient__box-value' }, value) : null,
        ...rest);
}

function compareBadge(doc) {
    if (doc.identity === 'match') return statusBadge({ tone: 'success', children: t('clinician.patient.match') });
    if (doc.identity === 'mismatch') return statusBadge({ tone: 'error', children: t('clinician.patient.mismatch') });
    return statusBadge({ tone: 'neutral', children: t('clinician.patient.unverifiable') });
}

function fileTable(docs, { pages = true, compareKey = 'clinician.patient.col.compare' } = {}) {
    const dash = t('clinician.intake.note.empty');
    return h('div', { class: 'cl-cases__list' }, h('table', { class: `cl-cases__table cl-patient__files cl-patient__files--${pages ? 'check' : 'reason'}` },
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t(pages ? 'clinician.patient.col.file' : 'clinician.remove.col.file')),
            h('th', { scope: 'col' }, t('clinician.patient.col.name')),
            h('th', { scope: 'col' }, t('clinician.patient.col.birth')),
            h('th', { scope: 'col' }, t(compareKey)))),
        h('tbody', {}, ...docs.map((doc) => h('tr', { dataset: { identity: doc.identity || 'none' } },
            h('td', {}, pages && doc.page ? `${doc.fileName} p.${doc.page}` : doc.fileName),
            h('td', {}, doc.identity === 'unverifiable' || !doc.patientName ? dash : doc.patientName),
            h('td', {}, doc.identity === 'unverifiable' || !doc.birthDate ? dash : doc.birthDate),
            h('td', {}, h('div', { class: 'cl-cases__status-line cl-cases__status-line--reason' },
                doc.added ? h('span', { class: 'cl-patient__added' }, statusBadge({ tone: 'brand-soft', children: t('clinician.patient.added') })) : null,
                compareBadge(doc))))))));
}

/* ------------------------------------------------------------ 03.03 */

function registrationBox() {
    const reg = view.registration;
    // 12-16 PO: v1.0 에는 병원 등록 이름 · 생년월일이 들어오는 곳이 없다. 칸은 등록 값
    // (등록번호 · 진료 예정일 · 지운 기록)이 있을 때만 보이고, 없으면 숨긴다
    if (!reg || (!reg.mrn && !reg.cleared && !reg.visitDate)) return null;
    const rest = [reg.visitDate ? t('clinician.patient.reg_visit', { date: shortDate(reg.visitDate) }) : null, t(ROUTE_KEYS[reg.route] || ROUTE_KEYS.direct)].filter(Boolean).join(', ');
    const line = reg.mrn
        ? t('clinician.patient.reg_line', { mrn: reg.mrn, rest })
        : reg.cleared ? t('clinician.patient.reg_cleared', { name: reg.cleared.name || '', at: shortStamp(reg.cleared.at), rest }) : rest;
    const children = [h('p', { class: 'cl-patient__box-note' }, line)];
    if (reg.mrn) {
        const clear = button({ variant: 'secondary', size: 'xs', label: t('clinician.patient.reg_clear'), onClick: clearMrn });
        children.push(h('div', { class: 'cl-patient__reg-clear' }, h('p', { class: 'cl-patient__box-note' }, t('clinician.patient.reg_hint')), clear));
    }
    // 이름 · 생년월일은 병원 등록 값이 올 때만(기록에서 찾은 값을 등록 정보로 보이지 않는다)
    const value = reg.name ? t('clinician.patient.value', { name: reg.name, birth: reg.birthDate || '' }) : null;
    return box(t('clinician.patient.box_registration'), value, ...children);
}

async function clearMrn() {
    const result = await api(`${API}/${encodeURIComponent(view.ref)}/registration/clear`, { method: 'POST' });
    if (handleAuthFailure(result)) return;
    if (!result.ok) { view.error = t('clinician.patient.save_failed'); drawCheck(); return; }
    view.registration = result.data;
    view.agreed = false;
    drawCheck();
}

function drawCheck() {
    const docs = view.data.documents;
    const matched = docs.filter((d) => d.identity === 'match');
    const excluded = docs.length - matched.length;
    const p = view.data.patient;
    const first = matched[0];
    const reg = view.registration;
    const withMrn = Boolean(reg?.mrn);
    const scope = excluded
        ? t('clinician.patient.scope_count_excluded', { n: matched.length, m: excluded })
        : t('clinician.patient.scope_count', { n: matched.length });
    const boxes = [
        box(t('clinician.patient.box_patient'), t('clinician.patient.value', { name: p.name || '', birth: p.birthDate || '' }), h('p', { class: 'cl-patient__box-note' }, source(first))),
        box(t('clinician.patient.box_scope'), scope, ...(excluded ? [h('p', { class: 'cl-patient__box-note' }, t('clinician.patient.excluded', { n: excluded }))] : [])),
    ];
    const regBox = registrationBox();
    if (regBox) boxes.push(regBox);
    const agree = h('input', { type: 'checkbox', id: 'cl-patient-agree' });
    agree.checked = Boolean(view.agreed);
    const confirm = button({ variant: 'primary', size: 'sm', label: t('clinician.intake.patient_check'), disabled: !view.agreed, onClick: save });
    agree.addEventListener('change', () => { view.agreed = agree.checked; confirm.disabled = !agree.checked; });
    const guide = withMrn ? t('clinician.patient.guide_mrn') : reg?.cleared ? t('clinician.patient.guide_cleared') : t('clinician.patient.guide_mismatch');
    const parts = [
        h('div', { class: 'cl-patient__head' },
            h('h1', { class: 'cl-patient__title' }, t('clinician.patient.title')),
            h('p', { class: 'cl-patient__lead' }, t(reg?.name ? 'clinician.patient.lead_registration' : 'clinician.patient.lead'))),
    ];
    // ⑨ 확인한 뒤 대조 대상 파일이 추가된 경우에만
    if (view.data.recheck) parts.push(notice({ tone: 'warning', children: t('clinician.patient.recheck') }));
    parts.push(
        h('div', { class: `cl-patient__boxes cl-patient__boxes--${boxes.length}` }, ...boxes),
        fileTable(docs, reg?.name ? { compareKey: 'clinician.patient.col.compare_registration' } : {}),
        h('label', { class: 'cl-patient__agree', for: 'cl-patient-agree' }, agree, h('span', {}, t(withMrn ? 'clinician.patient.agree_mrn' : 'clinician.patient.agree'))),
    );
    if (view.error) parts.push(h('p', { class: 'field__error', role: 'alert' }, view.error));
    parts.push(
        h('p', { class: 'cl-patient__note' }, guide),
        h('p', { class: 'cl-patient__note' }, t('clinician.patient.no_source')),
    );
    view.root.replaceChildren(
        caseBar(true),
        h('div', { class: 'cl-patient__body' }, ...parts),
        actionBar({
            label: t('clinician.patient.title'),
            left: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.open_cases'), onClick: () => location.assign(withLang('/mediup/cases')) })],
            right: [button({ variant: 'secondary', size: 'sm', label: t('clinician.patient.report_mismatch'), onClick: reportMismatch }), confirm],
        }),
    );
}

async function check(method) {
    return api(`${V2}/${encodeURIComponent(view.ref)}/identity-checks`, {
        method: 'POST', body: { method, documentSetVersion: view.data.documentSetVersion },
    });
}

async function save() {
    if (!view.agreed) return;
    view.error = null;
    const result = await check('attest');
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        if (result.error.code === 'ROLE_CHECK_DISABLED') { location.replace(withLang('/mediup/cases')); return; }
        if (result.error.code === 'CASE_PATIENT_MISMATCH') { location.replace(withLang(`/mediup/cases/${encodeURIComponent(view.ref)}/reason`)); return; }
        // 확인란은 그대로 두고 오류 문구, 다시 시도
        view.error = t('clinician.patient.save_failed');
        drawCheck();
        return;
    }
    openResult();
}

async function openResult() {
    // ⑫ 미리 만든 요약이 있으면 04.01, 아직이면 04.02. 요청한 보기가 있으면 그것
    const ref = encodeURIComponent(view.ref);
    const wanted = new URLSearchParams(location.search).get('next');
    if (wanted && /^\/mediup\/cases\/[^/]+\/[a-z/-]+$/.test(wanted)) { location.replace(withLang(wanted)); return; }
    const state = await api(`${V2}/${ref}`);
    const ready = state.ok && state.data.status === 'ready';
    location.replace(withLang(`/mediup/cases/${ref}/${ready ? 'summary' : 'progress'}`));
}

function reportMismatch() {
    const ok = button({ variant: 'danger', size: 'sm', label: t('clinician.patient.report_mismatch') });
    const back = button({ variant: 'secondary', size: 'sm', label: t('clinician.patient.mismatch_keep') });
    const message = h('p', { class: 'field__error', role: 'alert', hidden: true });
    const { close } = openDialog({
        title: t('clinician.patient.mismatch_confirm'),
        body: [h('p', { class: 'cl-dialog__text' }, t('clinician.patient.mismatch_confirm_text')), message],
        cancel: back,
        primary: ok,
    });
    ok.addEventListener('click', async () => {
        ok.disabled = true;
        const result = await check('report_mismatch');
        if (handleAuthFailure(result)) return;
        if (!result.ok) { ok.disabled = false; message.textContent = t('clinician.patient.save_failed'); message.hidden = false; return; }
        close();
        location.assign(withLang(`/mediup/cases/${encodeURIComponent(view.ref)}/reason`));
    });
}

/* ------------------------------------------------------------ 03.04 */

/** 03.04 ⑤ [파일 목록 보기]: 파일별 추출값과 부족 항목. 원문 본문은 싣지 않는다 */
function filesPane(docs, onClose) {
    const line = (key, value) => h('p', { class: 'cl-patient__file-value' }, h('span', {}, t(key)), value || t('clinician.intake.note.empty'));
    const rows = docs.map((doc) => {
        const missing = [
            doc.patientName ? null : t('clinician.patient.col.name'),
            doc.birthDate ? null : t('clinician.patient.col.birth'),
        ].filter(Boolean);
        return h('li', { class: 'cl-pane__row', dataset: { identity: doc.identity || 'none' } },
            h('p', { class: 'cl-pane__file' }, doc.page ? `${doc.fileName} p.${doc.page}` : doc.fileName),
            h('div', { class: 'cl-pane__state' }, compareBadge(doc)),
            line('clinician.patient.col.name', doc.patientName),
            line('clinician.patient.col.birth', doc.birthDate),
            missing.length ? h('p', { class: 'cl-pane__reason' }, t('clinician.reason.missing', { list: missing.join(', ') })) : null);
    });
    return h('section', { class: 'cl-pane', 'aria-labelledby': 'cl-files-title' },
        h('div', { class: 'cl-pane__head' },
            h('div', { class: 'cl-pane__heading' },
                h('h2', { class: 'cl-pane__title', id: 'cl-files-title', tabindex: '-1' }, t('clinician.reason.files_title')),
                metaText({ size: 14, children: t('clinician.reason.files_count', { n: docs.length }) })),
            h('div', { class: 'cl-pane__tools' }, iconButton({ label: t('clinician.reason.files_close'), icon: 'x', onClick: onClose }))),
        h('div', { class: 'cl-pane__body' }, h('ul', { class: 'cl-pane__list' }, ...rows)));
}

function drawReason() {
    const docs = view.data.documents;
    const odd = docs.filter((d) => d.identity === 'mismatch');
    const none = !docs.some((d) => d.identity === 'match' || d.identity === 'mismatch');
    const p = view.data.patient;
    const first = docs.find((d) => d.identity === 'match');
    const oddNames = odd.map((d) => d.fileName).join(', ');
    // [환자 불일치로 처리]로 온 건은 다른 파일이 없다. 파일 이름이 든 문장을 쓰지 않는다
    const reported = !none && !odd.length;
    const title = view.staff && !none && !reported ? t('clinician.reason.title_staff') : t('clinician.reason.title');
    // 모든 문서가 이름 · 생년월일까지 모든 값이 빈 문서(ALL_EMPTY, 추가 지시 4.2). 판정은
    // 공용 읽기 판정(extractStatus empty). 이름 · 생년월일만 못 찾은 경우는 지금 문구 그대로
    const allEmpty = none && docs.length > 0 && docs.every((d) => d.extractStatus === 'empty');
    const banner = allEmpty ? t('clinician.reason.banner_all_empty') : none ? t('clinician.reason.banner_none') : reported ? t('clinician.reason.banner_reported') : t('clinician.reason.banner');
    const scopeValue = none ? t('clinician.reason.scope_none') : reported ? t('clinician.patient.report_mismatch') : t('clinician.reason.scope_mismatch', { file: oddNames });
    const scopeNote = allEmpty
        ? t('clinician.reason.all_empty_body')
        : none || reported
        ? t('clinician.reason.no_manual')
        : [t(view.staff ? 'clinician.reason.staff_line' : 'clinician.reason.file_line', { file: oddNames }), view.auto ? t('clinician.reason.auto_line') : '', t('clinician.reason.no_manual')].filter(Boolean).join(' ');
    const boxes = [
        box(t('clinician.patient.box_found'), p.name ? t('clinician.patient.value', { name: p.name, birth: p.birthDate || '' }) : t('clinician.intake.note.empty'), h('p', { class: 'cl-patient__box-note' }, source(first))),
        box(t('clinician.patient.box_scope'), scopeValue, h('p', { class: 'cl-patient__box-note' }, scopeNote)),
    ];
    view.filesOpen = Boolean(view.filesOpen);
    const pane = h('aside', { class: 'cl-source cl-patient__pane', id: 'files-pane', 'aria-label': t('clinician.reason.files_title'), hidden: !view.filesOpen });
    const open = (on) => {
        view.filesOpen = on;
        pane.hidden = !on;
        toggle.setAttribute('aria-expanded', String(on));
        (on ? pane.querySelector('h2') : toggle).focus();
    };
    pane.append(filesPane(docs, () => open(false)));
    pane.addEventListener('keydown', (event) => { if (event.key === 'Escape') { event.preventDefault(); open(false); } });
    const toggle = button({ variant: 'primary', size: 'sm', label: t('clinician.reason.files'), onClick: () => open(!view.filesOpen) });
    toggle.setAttribute('aria-expanded', String(view.filesOpen));
    toggle.setAttribute('aria-controls', 'files-pane');
    const reintake = button({
        variant: 'secondary', size: 'sm', label: t('clinician.reason.reintake'), disabled: view.limited,
        onClick: () => location.assign(withLang(`/mediup/cases/${encodeURIComponent(view.ref)}/delete?mode=reintake&from=mismatch`)),
    });
    const home = view.staff ? '/mediup/intake' : '/mediup/cases';
    const limitNote = view.limited ? [h('p', { class: 'cl-patient__note cl-patient__note--end' }, t('clinician.reason.no_new'))] : [];
    const body = h('div', { class: 'cl-patient__body' },
        h('h1', { class: 'cl-patient__title' }, title),
        notice({ tone: 'error', children: banner }),
        h('div', { class: 'cl-patient__boxes cl-patient__boxes--2' }, ...boxes),
        fileTable(docs, { pages: false }),
        ...limitNote);
    const main = h('div', { class: 'cl-patient__main' },
        caseBar(!none),
        body,
        actionBar({
            label: title,
            left: [button({ variant: 'secondary', size: 'sm', label: t(view.staff ? 'clinician.intake.open_status' : 'clinician.action.open_cases'), onClick: () => location.assign(withLang(home)) })],
            right: [reintake, toggle],
        }));
    view.root.replaceChildren(h('div', { class: 'cl-patient__frame' }, main, pane));
}

