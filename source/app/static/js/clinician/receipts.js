/**
 * 03.02b 문서 접수 현황(문서접수 계정의 첫 화면). 환자 이름은 없고 상태만 보인다.
 * 서버: GET /api/v1/clinician/intake/cases, POST .../{ref}/assignee(⑩),
 * 삭제 요청 취소는 v2.0 대리 접수 API(POST /api/v1/intake-receipts/{ref}/deletion-request/cancel).
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { handleAuthFailure } from './session.js';
import { listFailed, stateView } from './states.js';
import { button, filterChipGroup, h, notice, openDialog, rowMenu, statusBadge, textLink } from './ui.js';
import { listHead, listNotices } from './list-notices.js';
import { personCombo } from './person-combo.js';

const API = '/api/v1/clinician/intake';
const FILTERS = ['all', 'auto', 'unassigned', 'reintake', 'violation', 'deleted'];
const AUTO_ONLY = new Set(['auto', 'unassigned', 'violation']);
const FILTER_KEYS = {
    all: 'clinician.receipts.filter.all', auto: 'clinician.receipts.filter.auto',
    unassigned: 'clinician.receipts.filter.unassigned', reintake: 'clinician.receipts.filter.reintake',
    violation: 'clinician.receipts.filter.violation', deleted: 'clinician.receipts.filter.deleted',
};
const STATUS = {
    processing: ['info', 'clinician.receipts.status.processing', 'running'],
    waiting: ['warning', 'clinician.receipts.status.waiting'],
    confirmed: ['success', 'clinician.receipts.status.confirmed'],
    blocked: ['error', 'clinician.receipts.status.blocked'],
    replaced: ['neutral', 'clinician.receipts.status.replaced'],
    reassign_wait: ['warning', 'clinician.receipts.status.reassign_wait'],
    deletion: ['warning', 'clinician.receipts.status.deletion'],
    unassigned: ['warning', 'clinician.receipts.status.unassigned'],
};
const ROUTE_KEYS = { scan: 'clinician.receipts.route.scan', export: 'clinician.receipts.route.export' };

const view = { filter: 'all' };

/** 문서접수 계정의 헤더 단추와 경로 줄 첫 칸은 문서 접수 현황(03.02b)으로 간다 */
export function intakeHome() {
    const links = [document.querySelector('.cl-header__button[data-leave="list"]'), document.querySelector('#cl-crumbs a')];
    for (const link of links) {
        if (!link) continue;
        link.setAttribute('href', withLang('/mediup/intake'));
        const text = Array.from(link.childNodes).reverse().find((node) => node.nodeType === Node.TEXT_NODE && node.textContent.trim());
        if (text) text.textContent = ` ${t('clinician.receipts.title')} `;
    }
    const first = document.querySelector('#cl-crumbs li:first-child span[aria-current]');
    if (first) first.textContent = t('clinician.receipts.title');
}

function stamp(iso) {
    const format = new Intl.DateTimeFormat('en-CA', { timeZone: 'Asia/Seoul', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
    const p = {};
    for (const part of format.formatToParts(new Date(iso))) p[part.type] = part.value;
    return `${p.month}-${p.day} ${p.hour}:${p.minute}`;
}

function no(value) {
    return String(value).padStart(3, '0');
}

export function mount(panel) {
    view.panel = panel;
    const filter = new URLSearchParams(location.search).get('status');
    if (FILTERS.includes(filter)) view.filter = filter;
    intakeHome();
    view.live = h('div', { class: 'cl-cases__live', 'aria-live': 'polite' });
    view.body = h('div', { class: 'cl-cases__body' });
    panel.replaceChildren(h('div', { class: 'cl-cases cl-receipts' }, view.live, listNotices(), view.body));
    doneNotice(say);
    load();
}

async function load() {
    if (!view.data) stateView(view.body, { kind: 'loading', title: t('clinician.receipts.loading') });
    const result = await api(`${API}/cases?status=${view.filter}`);
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        view.data = null;
        if (result.status === 403) { stateView(view.body, { kind: 'forbidden' }); return; }
        listFailed(view.body, { code: result.error?.code, key: '03.02b', retry: load });
        return;
    }
    view.data = result.data;
    if (!view.data.autoIntake && AUTO_ONLY.has(view.filter)) { view.filter = 'all'; load(); return; }
    draw();
}

function setFilter(value) {
    view.filter = value;
    const next = new URL(location.href);
    if (value === 'all') next.searchParams.delete('status'); else next.searchParams.set('status', value);
    history.replaceState(history.state, '', next.pathname + next.search);
    load();
}

function head() {
    const add = button({ variant: 'primary', size: 'md', icon: 'plus', iconSize: 16, label: t('clinician.intake.title'), onClick: () => location.assign(withLang('/mediup/cases/new')) });
    return listHead(t('clinician.receipts.title'), t(view.data.autoIntake ? 'clinician.receipts.scope_auto' : 'clinician.receipts.scope'), add);
}

function boxes() {
    const s = view.data.summary;
    const auto = view.data.autoIntake;
    return h('div', { class: 'cl-receipts__boxes' },
        h('div', { class: 'cl-receipts__box' },
            h('p', { class: 'cl-receipts__box-label' }, t('clinician.receipts.box_scope')),
            h('p', { class: 'cl-receipts__box-value' }, auto ? t('clinician.receipts.box_today_auto', { n: s.today, m: s.todayAuto }) : t('clinician.receipts.box_today', { n: s.today })),
            h('p', { class: 'cl-receipts__box-note' }, auto ? t('clinician.receipts.box_counts_auto', { a: s.reintake, b: s.unassigned, c: s.violations }) : t('clinician.receipts.box_counts', { a: s.reintake }))),
        h('div', { class: 'cl-receipts__box' },
            h('p', { class: 'cl-receipts__box-label' }, t('clinician.receipts.box_shown')),
            h('p', { class: 'cl-receipts__box-value' }, t('clinician.receipts.box_closed'))));
}

function chips() {
    const values = FILTERS.filter((f) => view.data.autoIntake || !AUTO_ONLY.has(f));
    return filterChipGroup({
        label: t('clinician.receipts.col.status'),
        value: view.filter,
        chips: values.map((value) => ({ value, count: view.data.counts[value] ?? 0, children: t(FILTER_KEYS[value]) })),
        onChange: setFilter,
    });
}

function statusCell(item) {
    const [tone, key, progress] = STATUS[item.status] || STATUS.processing;
    const cell = h('td', { class: 'cl-cases__status' },
        statusBadge({ tone, children: t(key, { no: no(item.replacementNo ?? '') }), ...(progress ? { progress } : {}) }));
    if (item.uploadIncomplete) {
        // 전송 미완료: 보조 문구만(봉인 전이라 사유 화면이 없다)
        cell.append(h('p', { class: 'meta-text' }, t('clinician.cases.meta.upload_incomplete')));
    } else if (item.status === 'blocked' && item.failed) {
        // Q-C25: 모든 파일 처리 실패. 04.11 은 의료진 화면이라 링크 없이 보조 문구만
        cell.append(h('p', { class: 'meta-text' }, t('clinician.cases.meta.processing_failed')));
    } else if (item.status === 'blocked') {
        // ⑤ 사유 보기 → 03.04(식별값 대조 결과만)
        cell.append(h('div', {}, textLink({ href: withLang(`/mediup/cases/${encodeURIComponent(item.caseRef)}/reason`), size: 'xs', children: t('clinician.action.view_reason') })));
    }
    return cell;
}

function assigneeCell(item) {
    if (item.canAssign) {
        return h('td', {}, button({ variant: 'secondary', size: 'xs', label: t('clinician.receipts.assign'), onClick: () => assign(item) }));
    }
    if (!item.assignee) return h('td', {}, t('clinician.intake.note.empty'));
    return h('td', {}, t('clinician.receipts.assignee_value', { name: item.assignee.name, dept: item.assignee.dept || '' }));
}

function menuCell(item) {
    const items = [];
    if (item.menu.deleteRequest) {
        items.push({
            label: t('clinician.receipts.menu.delete'), description: t('clinician.receipts.menu.delete_hint'),
            onSelect: () => location.assign(withLang(`/mediup/cases/${encodeURIComponent(item.caseRef)}/delete`)),
        });
    }
    if (item.menu.cancelDelete) items.push({ label: t('clinician.receipts.menu.cancel'), onSelect: () => cancelDelete(item) });
    return h('td', { class: 'cl-cases__menu' }, items.length ? rowMenu({ label: t('clinician.receipts.row_menu'), items }) : '');
}

// ⑪ 위반 사유(운영콘솔 감시 사유 코드). 크기 · 파일 수는 기준값을 붙인다
const VIOLATION_REASONS = {
    FOLDER_NAME_INVALID: 'clinician.receipts.why.folder',
    FORMAT_NOT_ALLOWED: 'clinician.receipts.why.type',
    FILE_UNREADABLE: 'clinician.receipts.why.unreadable',
    FILE_ENCRYPTED: 'clinician.receipts.why.encrypted',
    EMPTY_FOLDER: 'clinician.receipts.why.empty',
    FILE_TOO_LARGE: 'clinician.receipts.why.large',
    APPOINTMENT_DATE_PASSED: 'clinician.receipts.why.passed',
    FILE_COUNT_EXCEEDED: 'clinician.receipts.why.many',
};
const VIOLATION_LIMITS = { FILE_TOO_LARGE: 'clinician.receipts.why.large_limit', FILE_COUNT_EXCEEDED: 'clinician.receipts.why.many_limit' };

function violationReason(v) {
    if (v.threshold && VIOLATION_LIMITS[v.reason]) return t(VIOLATION_LIMITS[v.reason], { n: v.threshold.value });
    return t(VIOLATION_REASONS[v.reason] || 'clinician.receipts.why.folder');
}

function table() {
    const data = view.data;
    if (view.filter === 'violation') {
        // ⑪ 인입 규칙 위반: 폴더 위치(진료과/담당의까지), 파일 수, 저장 시각, 사유. 줄 동작 없음
        if (!data.violations.length) {
            const box = h('div', { class: 'cl-cases__list' });
            stateView(box, { kind: 'empty', title: t('clinician.receipts.violation_empty') });
            return box;
        }
        return h('div', { class: 'cl-cases__list' }, h('table', { class: 'cl-cases__table cl-cases__table--receipts cl-cases__table--violations' },
            h('thead', {}, h('tr', {}, ...['clinician.receipts.col.folder', 'clinician.receipts.col.assignee', 'clinician.receipts.col.saved', 'clinician.receipts.col.status'].map((key) => h('th', { scope: 'col' }, t(key))))),
            h('tbody', {}, ...data.violations.map((v) => h('tr', { dataset: { violationRef: v.violationRef } },
                h('td', {}, t('clinician.receipts.violation_folder', { folder: v.folder || '', n: v.fileCount })),
                h('td', {}, v.assignee ? t('clinician.receipts.assignee_value', { name: v.assignee.name, dept: v.assignee.dept || '' }) : t('clinician.intake.note.empty')),
                h('td', {}, v.savedAt ? stamp(v.savedAt) : t('clinician.intake.note.empty')),
                h('td', {}, h('div', { class: 'cl-cases__status-line cl-cases__status-line--reason' }, statusBadge({ tone: 'error', children: t('clinician.receipts.status.violation') }), h('span', { class: 'meta-text' }, violationReason(v)))))))));
    }
    if (!data.items.length) {
        const box = h('div', { class: 'cl-cases__list' });
        stateView(box, { kind: 'empty', title: t(view.filter === 'all' ? 'clinician.receipts.empty' : 'clinician.receipts.empty_filter') });
        return box;
    }
    return h('div', { class: 'cl-cases__list' }, h('table', { class: 'cl-cases__table cl-cases__table--receipts' },
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t('clinician.receipts.col.case')),
            h('th', { scope: 'col' }, t('clinician.receipts.col.assignee')),
            h('th', { scope: 'col' }, t('clinician.receipts.col.received')),
            h('th', { scope: 'col' }, t('clinician.receipts.col.status')),
            h('th', { scope: 'col' }, h('span', { class: 'cl-visually-hidden' }, t('clinician.receipts.row_menu'))))),
        h('tbody', {}, ...data.items.map((item) => h('tr', { dataset: { caseRef: item.caseRef } },
            h('td', {}, item.auto
                ? t('clinician.receipts.case_auto', { no: no(item.displayNo), count: item.documents, route: t(ROUTE_KEYS[item.route] || ROUTE_KEYS.scan) })
                : t('clinician.receipts.case', { no: no(item.displayNo), count: item.documents })),
            assigneeCell(item),
            h('td', {}, stamp(item.receivedAt)),
            statusCell(item),
            menuCell(item))))));
}

function draw() {
    const notes = [];
    if (view.filter === 'violation') notes.push(h('p', { class: 'cl-cases__note' }, t('clinician.receipts.violation_note')));
    else notes.push(
        h('p', { class: 'cl-cases__note' }, t('clinician.receipts.after_confirm')),
        h('p', { class: 'cl-cases__note' }, t('clinician.receipts.change_note')),
        h('p', { class: 'cl-cases__note' }, t('clinician.receipts.no_names')),
    );
    view.body.removeAttribute('aria-busy');
    view.body.replaceChildren(head(), boxes(), chips(), table(), ...notes);
}

function say(text) {
    view.live.replaceChildren(notice({ tone: 'success', children: text }));
}

async function assign(item) {
    const target = personCombo({ id: 'cl-receipts-assignee', onChange: (ref) => { ok.disabled = !ref; } });
    const message = h('p', { class: 'field__error', role: 'alert', hidden: true });
    const ok = button({ variant: 'primary', size: 'sm', label: t('clinician.receipts.assign'), disabled: true });
    const back = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.close') });
    const list = await api(`${API}/assignees`);
    if (handleAuthFailure(list)) return;
    if (list.ok) {
        target.setItems(list.data.items);
    } else {
        message.textContent = t('clinician.intake.assignee_error');
        message.hidden = false;
    }
    const { close } = openDialog({
        title: t('clinician.receipts.assign_title'),
        body: [h('label', { class: 'field__label', for: 'cl-receipts-assignee' }, t('clinician.receipts.assign_label')), target.node, message],
        cancel: back,
        primary: ok,
        initialFocus: target.input,
    });
    ok.addEventListener('click', async () => {
        ok.disabled = true;
        const result = await api(`${API}/cases/${encodeURIComponent(item.caseRef)}/assignee`, { method: 'POST', body: { assigneeRef: target.value() } });
        if (handleAuthFailure(result)) return;
        if (!result.ok) { ok.disabled = false; message.textContent = t('clinician.receipts.action_failed'); message.hidden = false; return; }
        close();
        say(t('clinician.receipts.assign_done', { name: result.data.assignee.name, dept: result.data.assignee.dept || '' }));
        load();
    });
}

function cancelDelete(item) {
    const ok = button({ variant: 'primary', size: 'sm', label: t('clinician.receipts.menu.cancel') });
    const back = button({ variant: 'secondary', size: 'sm', label: t('clinician.receipts.cancel_keep') });
    const message = h('p', { class: 'field__error', role: 'alert', hidden: true });
    const { close } = openDialog({
        title: t('clinician.receipts.cancel_title'),
        body: [h('p', { class: 'cl-dialog__text' }, t('clinician.receipts.cancel_text')), message],
        cancel: back,
        primary: ok,
    });
    ok.addEventListener('click', async () => {
        ok.disabled = true;
        const result = await api(`/api/v1/intake-receipts/${encodeURIComponent(item.caseRef)}/deletion-request/cancel`, { method: 'POST' });
        if (handleAuthFailure(result)) return;
        if (!result.ok) { ok.disabled = false; message.textContent = t('clinician.receipts.action_failed'); message.hidden = false; return; }
        close();
        load();
    });
}

/** 03.05 삭제 요청을 마치고 넘어오면 완료 알림(Q-C40). 주소의 표시는 지운다 */
export function doneNotice(show) {
    const params = new URLSearchParams(location.search);
    if (params.get('done') !== 'delete_requested') return;
    params.delete('done');
    const text = params.toString();
    history.replaceState(history.state, '', `${location.pathname}${text ? `?${text}` : ''}`);
    show(t('clinician.remove.done'));
}
