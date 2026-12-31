/**
 * ADM 03.09a 진료과와 담당의 폴더
 *
 * 의료진 계정으로 만들어진 스캔 폴더의 상태와 진료과 기본 담당. 폴더는 계정에서 만들고
 * 사람이 손대지 않는다. 시스템관리자는 폴더를 다시 만들고 점검하며, 계정관리자는 기본 담당을
 * 정하고 진료과를 더하거나 이름을 바꾼다(Q-62). 환자 폴더 이름과 파일명은 보이지 않는다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { badge, banner, button, dialog, failed, forbidden, h, loading, ready, showFlash, textLink, toast } from './ui.js';

const CHIPS = [
    ['all', 'console.folders.chip_all'],
    ['FAILED', 'console.folders.st_failed'],
    ['INACTIVE', 'console.folders.st_inactive'],
    ['RENAMED', 'console.folders.st_renamed'],
];
const STATUS = {
    CREATED: ['console.folders.st_created', 'success'],
    CREATING: ['console.folders.st_creating', 'info'],
    FAILED: ['console.folders.st_failed', 'error'],
    INACTIVE: ['console.folders.st_inactive', 'neutral'],
    RENAMED: ['console.folders.st_renamed', 'warning'],
    UNREACHABLE: ['console.folders.st_unreachable', 'warning'],
};
const ERRORS = {
    VERSION_CONFLICT: 'console.folders.err_changed',
    FOLDER_STATE_CHANGED: 'console.folders.err_changed',
    DEPT_EXISTS: 'console.folders.err_dept_exists',
    DEPT_NAME: 'console.folders.err_dept_name',
    DEPT_FIXED: 'console.folders.err_dept_fixed',
    ASSIGNEE_INVALID: 'console.folders.err_assignee',
    NO_CHANGE: 'console.folders.err_no_change',
};

function pad(n) {
    return String(n).padStart(2, '0');
}

/** 오늘이면 '오늘 06:58', 아니면 '11-20 17:02', 없으면 '–' */
function when(iso) {
    if (!iso) return '–';
    const day = new Date(iso);
    if (Number.isNaN(day.getTime())) return '–';
    const time = `${pad(day.getHours())}:${pad(day.getMinutes())}`;
    return day.toDateString() === new Date().toDateString()
        ? t('console.folders.today', { time })
        : `${pad(day.getMonth() + 1)}-${pad(day.getDate())} ${time}`;
}

function statusBadge(status) {
    const [key, tone] = STATUS[status] || STATUS.CREATING;
    return badge(t(key), tone);
}

function errorText(error) {
    return t(ERRORS[error.code] || 'console.folders.err_save');
}

export function startFolders() {
    const root = document.getElementById('console-screen');
    const query = new URLSearchParams(location.search);
    const state = { q: '', sourceRef: query.get('source') || '', dept: '', status: 'all' };
    let data = null;
    let openMenu = null;
    let checkedNote = null;

    const search = h('input', {
        class: 'cs-input', type: 'search', name: 'q', maxlength: 80,
        placeholder: t('console.folders.search_placeholder'), 'aria-label': t('console.folders.search_label'),
    });
    const source = h('select', { class: 'cs-select', name: 'source', 'aria-label': t('console.folders.source_label') });
    const dept = h('select', { class: 'cs-select', name: 'dept', 'aria-label': t('console.folders.dept_label') });

    function closeMenu() {
        if (!openMenu) return;
        openMenu.menu.remove();
        openMenu.trigger.setAttribute('aria-expanded', 'false');
        openMenu = null;
    }
    document.addEventListener('click', (event) => {
        if (openMenu && !openMenu.menu.contains(event.target) && event.target !== openMenu.trigger) closeMenu();
    });
    document.addEventListener('keydown', (event) => {
        if (event.key === 'Escape' && openMenu) {
            const trigger = openMenu.trigger;
            closeMenu();
            trigger.focus();
        }
    });
    window.addEventListener('scroll', closeMenu, true);
    window.addEventListener('resize', closeMenu);

    async function load() {
        closeMenu();
        loading(root);
        const params = new URLSearchParams({ status: state.status });
        if (state.q) params.set('q', state.q);
        if (state.sourceRef) params.set('sourceRef', state.sourceRef);
        if (state.dept) params.set('dept', state.dept);
        try {
            data = await api('GET', `/folders?${params}`);
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.folders.err_load'), load);
            return;
        }
        render();
        showFlash();
    }

    function tiles() {
        const s = data.summary;
        const tile = (label, value, note) => h('div', { class: 'cs-tile' },
            h('p', { class: 'cs-tile__label' }, label),
            h('p', { class: 'cs-tile__value' }, value),
            h('p', { class: 'cs-tile__note' }, note));
        return h('div', { class: 'cs-tiles cs-tiles--3' },
            tile(t('console.folders.tile_depts'), t('console.folders.count', { n: s.depts }), t('console.folders.tile_depts_note', { n: s.sources })),
            tile(t('console.folders.tile_folders'), t('console.folders.count', { n: s.folders }), t('console.folders.tile_folders_note', { n: s.clinicians })),
            tile(t('console.folders.tile_attention'), t('console.folders.count', { n: s.attention }),
                t('console.folders.tile_attention_note', { failed: s.failed, inactive: s.inactive })));
    }

    function toolbar() {
        source.replaceChildren(...data.sources.map((s) => h('option', { value: s.sourceRef }, t('console.folders.source_option', { name: s.name }))));
        source.value = data.sourceRef || '';
        dept.replaceChildren(h('option', { value: '' }, t('console.folders.dept_all')),
            ...data.departments.map((name) => h('option', { value: name }, t('console.folders.dept_option', { name }))));
        dept.value = data.departments.includes(state.dept) ? state.dept : '';
        search.value = state.q;
        return h('form', { class: 'cs-toolbar', role: 'search', onsubmit: (event) => {
            event.preventDefault();
            state.q = search.value.trim();
            state.sourceRef = source.value;
            state.dept = dept.value;
            load();
        } }, search, source, dept, h('button', { type: 'submit', class: 'cs-btn cs-btn--secondary cs-btn--md' }, t('console.folders.search')));
    }

    function chips() {
        return h('div', { class: 'cs-chips', role: 'group', 'aria-label': t('console.folders.chips') }, CHIPS.map(([value, key]) => h('button', {
            type: 'button', class: 'cs-chip', 'aria-pressed': String(state.status === value), dataset: { filter: value },
            onclick: () => { state.status = value; load(); },
        }, t(key), h('span', { class: 'cs-chip__count' }, data.counts[value]))));
    }

    /** ⑤ [기본 담당 지정] 대화상자: 그 진료과 사용 중 의료진, 정하지 않음 */
    function assignDialog(item) {
        const name = 'default-assignee';
        const options = [
            ...item.candidates.map((c) => [c.ref, `${c.name} (${c.loginId})`]),
            ['', t('console.folders.unset')],
        ];
        const error = h('p', { class: 'cs-help cs-help--warn', role: 'alert' });
        dialog({
            title: t('console.folders.assign_title', { dept: item.dept }),
            body: [
                h('p', {}, t('console.folders.assign_body')),
                h('div', { class: 'cs-options cs-options--stack', role: 'radiogroup', 'aria-label': t('console.folders.assign_title', { dept: item.dept }) },
                    options.map(([value, label]) => h('label', { class: 'cs-option' },
                        h('input', { type: 'radio', name, value, checked: value === (item.defaultAssigneeRef || '') }), label))),
                error,
            ],
            actions: [
                { label: t('console.common.cancel'), variant: 'secondary', onclick: (close) => close() },
                {
                    label: t('console.folders.assign_confirm'), variant: 'primary', name: 'assign-confirm',
                    onclick: async (close) => {
                        const picked = document.querySelector(`input[name="${name}"]:checked`);
                        try {
                            await api('PUT', '/folders/default-assignee', {
                                dept: item.dept, assigneeRef: picked && picked.value ? picked.value : null, expectedVersion: item.version,
                            });
                            close();
                            toast(t('console.folders.assigned'));
                            load();
                        } catch (failure) {
                            error.textContent = errorText(failure);
                        }
                    },
                },
            ],
        });
    }

    /** ⑨ [진료과 추가], ⑤ 줄 메뉴 '이름 바꾸기' */
    function deptDialog(item) {
        const input = h('input', { class: 'cs-input', id: 'console-dept-name', maxlength: 80, value: item ? item.dept : '' });
        const error = h('p', { class: 'cs-help cs-help--warn', role: 'alert' });
        dialog({
            title: item ? t('console.folders.rename_title', { dept: item.dept }) : t('console.folders.add_title'),
            body: [
                h('label', { class: 'cs-field', for: 'console-dept-name' }, h('span', { class: 'cs-field__label' }, t('console.folders.f_dept')), input),
                item ? h('p', { class: 'cs-help' }, t('console.folders.rename_help')) : null,
                error,
            ],
            actions: [
                { label: t('console.common.cancel'), variant: 'secondary', onclick: (close) => close() },
                {
                    label: item ? t('console.folders.rename_confirm') : t('console.folders.add_confirm'), variant: 'primary', name: 'dept-confirm',
                    onclick: async (close) => {
                        const value = input.value.trim();
                        if (!value) { error.textContent = t('console.folders.err_dept_name'); return; }
                        try {
                            if (item) await api('PUT', '/folders/departments', { name: item.dept, newName: value, expectedVersion: item.version });
                            else await api('POST', '/folders/departments', { name: value, requestId: requestId() });
                            close();
                            toast(item ? t('console.folders.renamed') : t('console.folders.added'));
                            load();
                        } catch (failure) {
                            error.textContent = errorText(failure);
                        }
                    },
                },
            ],
        });
    }

    function deptRow(item) {
        const actions = [];
        if (data.can.assign) {
            actions.push(button(t('console.folders.assign'), 'secondary', 'xs', { 'data-action': 'assign', onclick: () => assignDialog(item) }));
        }
        if (data.can.depts && item.renamable) {
            const more = h('button', {
                type: 'button', class: 'cs-btn cs-btn--secondary cs-btn--xs cs-more', 'aria-haspopup': 'menu', 'aria-expanded': 'false',
                'aria-label': t('console.folders.more', { dept: item.dept }), dataset: { action: 'more' },
            }, '⋯');
            more.addEventListener('click', (event) => {
                event.stopPropagation();
                if (openMenu?.trigger === more) { closeMenu(); return; }
                closeMenu();
                const menu = h('div', { class: 'cs-menu-pop', role: 'menu' },
                    h('button', { type: 'button', role: 'menuitem', class: 'cs-menu-pop__item', onclick: () => { closeMenu(); deptDialog(item); } },
                        t('console.folders.rename')));
                const box = more.getBoundingClientRect();
                menu.style.top = `${box.bottom + 4}px`;
                menu.style.right = `${document.documentElement.clientWidth - box.right}px`;
                document.body.append(menu);
                more.setAttribute('aria-expanded', 'true');
                openMenu = { menu, trigger: more };
                menu.querySelector('button').focus();
            });
            actions.push(h('span', { class: 'cs-menu-anchor' }, more));
        }
        const assignee = item.defaultAssigneeName || t('console.folders.unset');
        return h('tr', { class: 'cs-group-row', dataset: { dept: item.dept } },
            h('th', { scope: 'rowgroup' }, item.dept),
            h('td', {}, t('console.folders.doctors', { n: item.doctorCount })),
            h('td', { colspan: 2 }, t('console.folders.default', { name: assignee })),
            h('td', { class: 'cs-row-actions' }, actions));
    }

    function folderRow(item) {
        const result = h('span', { class: 'cs-help', 'aria-live': 'polite' });
        const actions = [];
        if (item.status === 'FAILED' && item.failReason === 'INVALID_CHARS') {
            actions.push(textLink(t('console.folders.account_link'), page('/console/accounts', { filter: 'folder_failed' })));
        }
        if (item.status === 'FAILED' && data.can.folders) {
            const retry = button(t('console.folders.recreate'), 'secondary', 'xs', { 'data-action': 'recreate' });
            retry.addEventListener('click', async () => {
                retry.disabled = true;
                cell.replaceChildren(statusBadge('CREATING'));
                try {
                    const res = await api('POST', `/folders/${encodeURIComponent(item.folderRef)}/recreate`, { requestId: requestId() });
                    cell.replaceChildren(statusBadge(res.result === 'CREATED' ? 'CREATED' : 'FAILED'));
                    if (res.result === 'CREATED') {
                        result.textContent = t('console.folders.recreated', { path: res.path });
                        retry.remove();
                    } else {
                        result.className = 'cs-help cs-help--warn';
                        result.textContent = res.result === 'INVALID_CHARS'
                            ? t('console.folders.invalid_chars')
                            : t('console.folders.recreate_failed', { ref: res.errorRef });
                        retry.disabled = false;
                    }
                } catch (failure) {
                    cell.replaceChildren(statusBadge(item.status));
                    result.className = 'cs-help cs-help--warn';
                    result.textContent = errorText(failure);
                    retry.disabled = false;
                }
            });
            actions.push(retry);
        }
        const cell = h('td', {}, statusBadge(item.status));
        return h('tr', { dataset: { folder: item.folderRef } },
            h('th', { scope: 'row' }, item.folderName),
            h('td', {}, t(item.accountStatus === 'suspended' ? 'console.status.suspended' : 'console.folders.in_use')),
            cell,
            h('td', {}, when(item.lastIntakeAt), item.status === 'FAILED' && item.failReason === 'INVALID_CHARS'
                ? h('span', { class: 'cs-help cs-help--warn' }, t('console.folders.invalid_reason')) : null),
            h('td', { class: 'cs-row-actions' }, actions, result));
    }

    function table() {
        if (!data.folders.length && !data.depts.length) {
            return h('p', { class: 'cs-state' }, t('console.folders.empty'));
        }
        const body = [];
        for (const item of data.depts) {
            body.push(deptRow(item));
            for (const folder of data.folders.filter((f) => f.dept === item.dept)) body.push(folderRow(folder));
        }
        return h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-folders', 'aria-labelledby': 'console-folders-title' },
            h('thead', {}, h('tr', {},
                ['console.folders.col_name', 'console.folders.col_account', 'console.folders.col_status', 'console.folders.col_last']
                    .map((key) => h('th', { scope: 'col' }, t(key))),
                h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.folders.col_actions'))))),
            h('tbody', {}, body)));
    }

    function bottom() {
        const items = [textLink(t('console.folders.intake_link'), page('/console/intake'))];
        if (data.can.depts) items.push(button(t('console.folders.add'), 'secondary', 'md', { 'data-action': 'add-dept', onclick: () => deptDialog(null) }));
        if (data.can.folders) {
            const check = button(t('console.folders.check'), 'secondary', 'md', { 'data-action': 'check-all' });
            check.addEventListener('click', async () => {
                check.disabled = true;
                try {
                    data = await api('POST', '/folders/check');
                    state.status = 'all';
                    checkedNote = t('console.folders.checked', { time: when(new Date().toISOString()) });
                    render();
                } catch (failure) {
                    check.disabled = false;
                    toast(errorText(failure));
                }
            });
            items.push(check);
        }
        return h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
            checkedNote ? h('span', { class: 'cs-help', id: 'console-folders-checked' }, checkedNote) : null, items));
    }

    function render() {
        const top = banner('info', t('console.folders.banner_title'), t('console.folders.banner'), { id: 'console-folders-state' });
        if (!data.auto) {
            ready(root, top, h('div', { class: 'cs-state' },
                h('p', {}, t('console.folders.off')), textLink(t('console.folders.intake_link'), page('/console/intake'))));
            return;
        }
        const down = data.sourceStatus === 'UNREACHABLE'
            ? banner('warning', t('console.folders.st_unreachable'), t('console.folders.unreachable', { time: when(data.checkedAt) }))
            : null;
        ready(root, top, down, tiles(), toolbar(), chips(),
            h('h2', { class: 'cs-section-title', id: 'console-folders-title' }, t('console.folders.section')),
            table(), bottom());
    }

    load();
}
