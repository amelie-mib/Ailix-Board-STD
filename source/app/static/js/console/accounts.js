/**
 * ADM 02.01 계정과 접근 권한
 *
 * 역할 · 승인 권한 · 상태 글자는 서버가 의료진 01.01 과 같은 말로 만들어 보낸다.
 * 검색어는 주소와 저장소에 남기지 않는다.
 */

import { t } from '../i18n.js';
import { api, page } from './http.js';
import { badge, banner as notice, failed, h, loading, ready, showFlash, textLink } from './ui.js';

const ROLE_OPTIONS = [
    ['all', 'console.accounts.role_all'],
    ['clinician', 'console.role.clinician'],
    ['support', 'console.role.support'],
    ['intake', 'console.role.intake'],
    ['ops', 'console.accounts.role_ops'],
];

const CHIPS = [
    ['all', 'console.accounts.chip_all'],
    ['suspended', 'console.status.suspended'],
    ['ending', 'console.accounts.chip_ending'],
    // 자동 인입 병원에서만(03.09a)
    ['folder_failed', 'console.accounts.chip_folder_failed'],
];
const FILTERS = CHIPS.map(([value]) => value);

export function startAccounts() {
    const root = document.getElementById('console-screen');
    const asked = new URLSearchParams(location.search).get('filter');
    const state = { q: '', role: 'all', dept: '', filter: FILTERS.includes(asked) ? asked : 'all' };
    let departments = [];

    const search = h('input', {
        class: 'cs-input', type: 'search', name: 'q', maxlength: 80,
        placeholder: t('console.accounts.search_placeholder'), 'aria-label': t('console.accounts.search_label'),
    });
    const role = h('select', { class: 'cs-select', name: 'role', 'aria-label': t('console.accounts.role_label') },
        ROLE_OPTIONS.map(([value, key]) => h('option', { value }, t(key))));
    const dept = h('select', { class: 'cs-select', name: 'dept', 'aria-label': t('console.accounts.dept_label') },
        h('option', { value: '' }, t('console.accounts.dept_all')));
    const toolbar = h('form', { class: 'cs-toolbar', role: 'search', onsubmit: (event) => {
        event.preventDefault();
        state.q = search.value.trim();
        state.role = role.value;
        state.dept = dept.value;
        load();
    } }, search, role, dept, h('button', { type: 'submit', class: 'cs-btn cs-btn--secondary cs-btn--md' }, t('console.accounts.search')));

    const banner = notice('neutral', t('console.accounts.banner_title'), t('console.accounts.banner_body'));
    const chips = h('div', { class: 'cs-chips', role: 'group', 'aria-label': t('console.accounts.chips') });
    const heading = h('h2', { class: 'cs-section-title', id: 'console-users-title' }, t('console.accounts.table'));
    const list = h('div', { id: 'console-users' });
    const below = h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
        textLink(t('console.accounts.roles_link'), page('/console/roles')),
        h('a', { class: 'cs-btn cs-btn--primary cs-btn--md', href: page('/console/accounts/new') }, t('console.accounts.create'))));

    function renderChips(counts) {
        chips.replaceChildren(...CHIPS.filter(([value]) => value !== 'folder_failed' || (counts ? 'folder_failed' in counts : state.filter === value)).map(([value, key]) => h('button', {
            type: 'button', class: 'cs-chip', 'aria-pressed': String(state.filter === value), dataset: { filter: value },
            onclick: () => { state.filter = value; load(); },
        }, t(key), counts ? h('span', { class: 'cs-chip__count' }, counts[value]) : null)));
    }

    function renderDepartments(values) {
        if (values.join('\n') === departments.join('\n')) return;
        departments = values;
        const current = dept.value;
        dept.replaceChildren(h('option', { value: '' }, t('console.accounts.dept_all')),
            ...values.map((value) => h('option', { value }, value)));
        dept.value = values.includes(current) ? current : '';
    }

    function table(users) {
        const head = h('thead', {}, h('tr', {},
            ['console.accounts.col_name', 'console.accounts.col_login', 'console.accounts.col_dept', 'console.accounts.col_role',
                'console.accounts.col_approve', 'console.accounts.col_status'].map((key) => h('th', { scope: 'col' }, t(key))),
            h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.accounts.col_action')))));
        const rows = users.length
            ? users.map((user) => h('tr', { dataset: { userRef: user.userRef } },
                h('th', { scope: 'row' }, user.name),
                h('td', {}, user.loginId),
                h('td', {}, user.dept || '–'),
                h('td', {}, user.roleText),
                h('td', {}, user.approveText),
                h('td', {}, badge(user.statusText, user.statusTone)),
                h('td', { class: 'cs-table__end' },
                    user.folderFailed ? [textLink(t('console.accounts.folder_link'), page('/console/folders')), ' '] : null,
                    textLink(t('console.accounts.detail'), page(`/console/accounts/${encodeURIComponent(user.userRef)}`)))))
            : [h('tr', {}, h('td', { colspan: 7 }, h('p', { class: 'cs-state' }, t('console.accounts.empty'))))];
        return h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table', 'aria-labelledby': 'console-users-title' },
            head, h('tbody', {}, rows)));
    }

    async function load() {
        renderChips(null);
        loading(list);
        const params = new URLSearchParams({ role: state.role, filter: state.filter });
        if (state.q) params.set('q', state.q);
        if (state.dept) params.set('dept', state.dept);
        try {
            const data = await api('GET', `/users?${params}`);
            renderDepartments(data.departments);
            renderChips(data.counts);
            ready(list, table(data.users));
        } catch (error) {
            if (error.status === 401) return;
            failed(list, t('console.accounts.error'), load);
        }
    }

    ready(root, banner, toolbar, chips, heading, list, below);
    showFlash();
    load();
}

