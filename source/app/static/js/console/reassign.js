/**
 * ADM 02.06 담당 의료진 재지정
 *
 * 담당 변경 요청 / 담당 재지정 대기 두 표를 칩으로 고른다. [담당 바꾸기]는 확인 대화상자 없이 실행하고
 * 줄 아래 결과 문구와 [되돌리기](병원 설정 시간, 기획 [제안] 10초)를 둔다. 문서 내용은 열지 않는다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { banner, button, dialog, failed, formatDate, h, loading, present, ready, showFlash, textLink } from './ui.js';

const REQUEST = 'REQUEST';
const PENDING = 'REASSIGN_PENDING';

const CHANNEL = {
    SELF: 'console.reassign.ch_self',
    DELEGATED: 'console.reassign.ch_delegated',
    AUTO_SCAN: 'console.reassign.ch_scan',
    AUTO_EXPORT: 'console.reassign.ch_export',
    BULK: 'console.reassign.ch_bulk',
};
const ROLE = {
    clinician: 'console.role.clinician',
    support: 'console.role.support',
    intake: 'console.role.intake',
};
const ASK = {
    NOT_MY_PATIENT: 'console.reassign.ask_not_mine',
    OTHER_DOCTOR: 'console.reassign.ask_other_doctor',
    OTHER: 'console.reassign.ask_other',
};
const HANDOVER = [
    ['DEPARTURE_HANDOVER', 'console.reassign.handover_departure'],
    ['LEAVE', 'console.reassign.handover_leave'],
    ['DEPT_MOVE', 'console.reassign.handover_dept'],
    ['OTHER', 'console.reassign.handover_other'],
];
/** 접근 중지 사유에서 고를 수 있는 인계 사유를 미리 고른다 */
const HANDOVER_FROM_STOP = { DEPARTURE: 'DEPARTURE_HANDOVER', LEAVE: 'LEAVE' };

const ERRORS = {
    ASSIGNMENT_CHANGED: 'console.reassign.err_changed',
    ASSIGNMENT_NOT_FOUND: 'console.reassign.err_changed',
    ASSIGNMENT_TARGET_INVALID: 'console.reassign.err_target',
    UNASSIGN_NOT_ALLOWED: 'console.reassign.unassign_blocked',
    UNDO_EXPIRED: 'console.reassign.err_undo',
};

function caseNo(no) {
    return t('console.reassign.case_no', { no: String(no).padStart(3, '0') });
}

function person(p) {
    if (!p) return '';
    return p.dept ? t('console.reassign.person', { name: p.name, dept: p.dept }) : p.name;
}

function visit(iso, today) {
    if (!iso) return '—';
    return iso === today ? t('console.reassign.today') : formatDate(iso);
}

function todayIso() {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, '0');
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

export function startReassign() {
    const root = document.getElementById('console-screen');
    const state = { type: new URLSearchParams(location.search).get('type') === PENDING ? PENDING : REQUEST, data: null, clinicians: null };
    let openMenu = null;

    const tiles = h('div', { class: 'cs-tiles' });
    const chips = h('div', { class: 'cs-chips', role: 'group', 'aria-label': t('console.reassign.chips') });
    const heading = h('h2', { class: 'cs-section-title', id: 'console-reassign-title' });
    const list = h('div', { id: 'console-reassign' });

    function closeMenu() {
        if (!openMenu) return;
        openMenu.menu.remove();
        openMenu.trigger.setAttribute('aria-expanded', 'false');
        openMenu = null;
    }
    document.addEventListener('click', (event) => {
        if (openMenu && !openMenu.menu.contains(event.target) && event.target !== openMenu.trigger) closeMenu();
    });
    window.addEventListener('scroll', closeMenu, true);
    window.addEventListener('resize', closeMenu);
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && openMenu) {
            const trigger = openMenu.trigger;
            closeMenu();
            trigger.focus();
        }
    });

    function tile(label, value, note) {
        return h('div', { class: 'cs-tile' },
            h('p', { class: 'cs-tile__label' }, t(label)),
            h('p', { class: 'cs-tile__value' }, value),
            h('p', { class: 'cs-tile__note' }, note));
    }

    function renderTop() {
        const c = state.data.counts;
        tiles.replaceChildren(
            tile('console.reassign.tile_requests', t('console.reassign.count', { n: c.requests }), t('console.reassign.tile_today', { n: c.todayRequests })),
            tile('console.reassign.tile_pending', t('console.reassign.count', { n: c.pending }), t('console.reassign.tile_suspended', { n: c.suspendedAccounts })),
            tile('console.reassign.tile_rules', t('console.reassign.rules_value'), t('console.reassign.rules_note')));
        chips.replaceChildren(...[[REQUEST, 'console.reassign.chip_requests', c.requests], [PENDING, 'console.reassign.chip_pending', c.pending]]
            .map(([value, key, n]) => h('button', {
                type: 'button', class: 'cs-chip', 'aria-pressed': String(state.type === value), dataset: { filter: value },
                onclick: () => {
                    if (state.type === value) return;
                    state.type = value;
                    const url = new URL(location.href);
                    if (value === PENDING) url.searchParams.set('type', PENDING); else url.searchParams.delete('type');
                    history.replaceState(null, '', url);
                    load();
                },
            }, t(key), h('span', { class: 'cs-chip__count' }, n))));
        heading.textContent = t(state.type === REQUEST ? 'console.reassign.chip_requests' : 'console.reassign.chip_pending');
    }

    function chooser(item) {
        const current = item.currentAssignee?.userRef;
        const wanted = state.type === REQUEST && item.requestedAssignee?.available ? item.requestedAssignee.userRef : '';
        const select = h('select', { class: 'cs-select cs-select--sm', name: 'assignee', 'aria-label': t('console.reassign.col_new') },
            h('option', { value: '' }, t('console.reassign.choose')),
            state.clinicians.filter((c) => c.userRef !== current).map((c) => h('option', { value: c.userRef, selected: c.userRef === wanted },
                c.userRef === wanted ? t('console.reassign.requested', { name: c.name }) : person(c))));
        return select;
    }

    function row(item) {
        const today = todayIso();
        const select = chooser(item);
        const unavailable = state.type === REQUEST && item.requestedAssignee && !item.requestedAssignee.available;
        const reason = state.type === PENDING
            ? h('select', { class: 'cs-select cs-select--sm', name: 'reason', 'aria-label': t('console.reassign.col_handover') },
                h('option', { value: '' }, t('console.reassign.handover_choose')),
                HANDOVER.map(([code, key]) => h('option', { value: code, selected: HANDOVER_FROM_STOP[item.reason] === code }, t(key))))
            : null;
        const change = button(t('console.reassign.change'), 'secondary', 'xs', { dataset: { action: 'reassign' } });
        const more = h('button', {
            type: 'button', class: 'cs-btn cs-btn--secondary cs-btn--xs cs-more', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
            'aria-label': t('console.reassign.more', { no: caseNo(item.displayNo) }), dataset: { action: 'more' },
        }, '⋯');
        const tr = h('tr', { dataset: { case: item.caseRef } });
        const result = h('tr', { class: 'cs-row-result', hidden: true }, h('td', { colspan: 7 }));
        const sync = () => { change.disabled = !select.value || (reason && !reason.value); };
        select.addEventListener('change', sync);
        reason?.addEventListener('change', sync);
        sync();

        function say(message, tone = 'success', extra = null) {
            result.hidden = false;
            result.firstChild.replaceChildren(h('p', { class: `cs-row-result__text cs-row-result__text--${tone}`, role: tone === 'error' ? 'alert' : 'status' }, message, extra));
        }

        function lock() {
            select.disabled = true;
            if (reason) reason.disabled = true;
            change.disabled = true;
            more.disabled = true;
        }

        async function failedWith(error) {
            if (error.status === 401) return;
            say(t(ERRORS[error.code] || 'console.state.error'), 'error');
            if (error.status === 409) setTimeout(load, 1500);
            else sync();
        }

        change.addEventListener('click', async () => {
            change.disabled = true;
            try {
                const done = await api('POST', `/assignments/${encodeURIComponent(item.caseRef)}/reassign`, {
                    newAssigneeRef: select.value, expectedVersion: item.version, requestId: requestId(),
                    ...(reason ? { reason: reason.value } : {}),
                });
                lock();
                const undo = button(t('console.reassign.undo'), 'ghost', 'xs', { dataset: { action: 'undo' } });
                say(t('console.reassign.changed', { no: caseNo(done.displayNo), name: done.newAssignee }), 'success', undo);
                const wait = Math.max(0, new Date(done.undoUntil).getTime() - Date.now());
                const timer = setTimeout(() => undo.remove(), wait);
                undo.addEventListener('click', async () => {
                    clearTimeout(timer);
                    undo.disabled = true;
                    try {
                        await api('POST', `/assignments/${encodeURIComponent(item.caseRef)}/undo`, { operationId: done.operationId, requestId: requestId() });
                        load();
                    } catch (error) {
                        undo.remove();
                        failedWith(error);
                    }
                });
            } catch (error) {
                failedWith(error);
            }
        });

        async function unassign() {
            closeMenu();
            try {
                const done = await api('POST', `/assignments/${encodeURIComponent(item.caseRef)}/unassign`, { expectedVersion: item.version, requestId: requestId() });
                lock();
                say(t('console.reassign.unset', { no: caseNo(done.displayNo), where: done.shownTo || t('console.reassign.dept_fallback') }));
            } catch (error) {
                failedWith(error);
            }
        }

        function reject() {
            closeMenu();
            const input = h('input', { class: 'cs-input', id: 'console-reject-reason', name: 'reason', maxlength: 200 });
            const error = h('p', { class: 'cs-error', role: 'alert', hidden: true });
            const box = dialog({
                title: t('console.reassign.reject_title'),
                body: [h('p', {}, t('console.reassign.reject_body')),
                    h('div', { class: 'cs-field' }, h('label', { class: 'cs-field__label', for: 'console-reject-reason' }, t('console.reassign.reject_reason')), input), error],
                actions: [
                    { label: t('console.common.cancel') },
                    { label: t('console.reassign.reject'), variant: 'primary', name: 'reject', onclick: async (close) => {
                        if (!input.value.trim()) return;
                        try {
                            await api('POST', `/assignments/${encodeURIComponent(item.caseRef)}/reject`, { reason: input.value.trim(), requestId: requestId() });
                            close();
                            tr.remove();
                            result.remove();
                            state.data.counts.requests -= 1;
                            renderTop();
                            if (!list.querySelector('tbody tr[data-case]')) renderList();
                        } catch (failure) {
                            if (failure.status === 401) return;
                            error.textContent = t(ERRORS[failure.code] || 'console.state.error');
                            error.hidden = false;
                            if (failure.status === 409) { close(); load(); }
                        }
                    } },
                ],
            });
            const submit = box.box.querySelector('[data-action="reject"]');
            submit.disabled = true;
            input.addEventListener('input', () => { submit.disabled = !input.value.trim(); });
        }

        more.addEventListener('click', (event) => {
            event.stopPropagation();
            if (openMenu?.trigger === more) { closeMenu(); return; }
            closeMenu();
            const unset = h('button', { type: 'button', role: 'menuitem', class: 'cs-menu-pop__item', disabled: !item.unassignAllowed, onclick: unassign }, t('console.reassign.unassign'));
            const menu = h('div', { class: 'cs-menu-pop', role: 'menu' },
                unset,
                !item.unassignAllowed ? h('p', { class: 'cs-menu-pop__help' }, t('console.reassign.unassign_blocked')) : null,
                state.type === REQUEST ? h('button', { type: 'button', role: 'menuitem', class: 'cs-menu-pop__item', onclick: reject }, t('console.reassign.reject_menu')) : null);
            // 표 틀이 넘침을 자르므로 화면 기준으로 띄운다
            const box = more.getBoundingClientRect();
            menu.style.top = `${box.bottom + 4}px`;
            menu.style.right = `${document.documentElement.clientWidth - box.right}px`;
            document.body.append(menu);
            more.setAttribute('aria-expanded', 'true');
            openMenu = { menu, trigger: more };
            (menu.querySelector('button:not([disabled])') || menu).focus?.();
        });

        const askText = state.type === REQUEST
            ? [t(ASK[item.reason] || 'console.reassign.ask_other'), item.memo ? `: ${item.memo}` : ''].join('')
            : null;
        tr.append(...present([
            h('td', {}, caseNo(item.displayNo)),
            h('td', {}, item.intakeChannel === 'BULK'
                ? t('console.reassign.ch_bulk_role', { role: item.uploaderRole ? t(ROLE[item.uploaderRole]) : '' })
                : t(CHANNEL[item.intakeChannel])),
            h('td', {}, visit(item.visitDate, today)),
            h('td', {}, person(item.currentAssignee)),
            state.type === REQUEST ? h('td', {}, askText) : null,
            h('td', {}, select, unavailable ? h('p', { class: 'cs-help cs-help--warn' }, t('console.reassign.requested_gone')) : null),
            state.type === PENDING ? h('td', {}, reason) : null,
            h('td', { class: 'cs-row-actions' }, change, h('span', { class: 'cs-menu-anchor' }, more))]));
        return [tr, result];
    }

    function renderList() {
        const items = state.data.items;
        if (!items.length) {
            ready(list, h('p', { class: 'cs-state' }, t(state.type === REQUEST ? 'console.reassign.empty_requests' : 'console.reassign.empty_pending')));
            return;
        }
        const head = state.type === REQUEST
            ? ['console.reassign.col_no', 'console.reassign.col_channel', 'console.reassign.col_visit', 'console.reassign.col_current', 'console.reassign.col_reason', 'console.reassign.col_new']
            : ['console.reassign.col_no', 'console.reassign.col_channel', 'console.reassign.col_visit', 'console.reassign.col_previous', 'console.reassign.col_new', 'console.reassign.col_handover'];
        ready(list, h('div', { class: 'cs-table-wrap' }, h('table', { class: `cs-table cs-reassign${state.type === REQUEST ? ' cs-reassign--request' : ''}`, 'aria-labelledby': 'console-reassign-title' },
            h('thead', {}, h('tr', {}, head.map((key) => h('th', { scope: 'col' }, t(key))),
                h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.reassign.col_actions'))))),
            h('tbody', {}, items.map(row)))));
    }

    async function load() {
        closeMenu();
        loading(list);
        try {
            const [data, people] = await Promise.all([
                api('GET', `/assignments?${new URLSearchParams({ type: state.type })}`),
                state.clinicians ? Promise.resolve(null) : api('GET', '/assignments/clinicians'),
            ]);
            state.data = data;
            if (people) state.clinicians = people.clinicians;
        } catch (error) {
            if (error.status === 401) return;
            if (!state.data) failed(root, t('console.reassign.error'), start);
            else failed(list, t('console.reassign.error'), load);
            return;
        }
        renderTop();
        renderList();
        showFlash();
    }

    function start() {
        loading(root);
        ready(root,
            banner('info', t('console.reassign.banner_title'), t('console.reassign.banner_body')),
            tiles, chips, heading, list,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, textLink(t('console.reassign.accounts_link'), page('/console/accounts')))));
        load();
    }

    start();
}
