/**
 * ADM 02.04 운영 역할과 권한 범위
 *
 * 역할 표와 문장은 고정이다. 역할마다 열 수 있는 메뉴는 서버의 메뉴 표(GET /roles)를 그대로 쓴다.
 * 계정관리자는 아래 '사용자별 운영 역할'에서 운영 역할과 추가 권한을 사유와 함께 바꾼다
 * (docs/open-questions.md Q-08 · Q-29). 보안담당자는 읽기만 한다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { banner, button, failed, h, linkLabel, loading, ready, textLink, toast } from './ui.js';

const SERVICE_ROWS = [
    ['console.role.clinician', 'console.roles.clinician_can', 'console.roles.clinician_cannot'],
    ['console.role.support', 'console.roles.support_can', 'console.roles.support_cannot'],
    ['console.role.intake', 'console.roles.intake_can', 'console.roles.intake_cannot'],
];

const OPS_ROWS = [
    ['operator', 'console.ops.operator', 'console.roles.operator_base', 'console.roles.operator_extra'],
    ['account_manager', 'console.ops.account_manager', 'console.roles.account_manager_base', 'console.roles.account_manager_extra'],
    ['policy_manager', 'console.ops.policy_manager', 'console.roles.policy_manager_base', 'console.roles.policy_manager_extra'],
    ['security_officer', 'console.ops.security_officer', 'console.roles.security_officer_base', 'console.roles.security_officer_extra'],
    ['system_admin', 'console.ops.system_admin', 'console.roles.system_admin_base', 'console.roles.system_admin_extra'],
    [null, 'console.roles.external', 'console.roles.external_base', 'console.roles.external_extra'],
];

/** 02.04 '역할별 동작 추가'. 메뉴만으로는 드러나지 않는 동작 */
const ROLE_ADDS = {
    security_officer: 'console.roles.detail_security',
    policy_manager: 'console.roles.detail_policy',
};

const EXTRA_LABEL = {
    reprocess: 'console.extra.reprocess',
    delete_run: 'console.extra.delete_run',
    audit_export: 'console.extra.audit_export',
    restore: 'console.extra.restore',
    update_apply: 'console.extra.update_apply',
    notice_post: 'console.extra.notice_post',
    release_approve: 'console.extra.release_approve',
};

const MENU_LABEL = {
    overview: 'console.menu.overview',
    accounts: 'console.menu.accounts',
    settings: 'console.menu.settings',
    jobs: 'console.menu.jobs',
    health: 'console.menu.health',
    audit: 'console.menu.audit',
    system: 'console.menu.system',
    support: 'console.menu.support',
};

const ERRORS = {
    SELF_PERMISSION_CHANGE: 'console.roles.err_self',
    VERSION_CONFLICT: 'console.roles.err_version',
    DUAL_ROLE_DISABLED: 'console.roles.err_dual',
    EXTRA_NEEDS_ROLE: 'console.roles.err_extra',
    LAST_ACCOUNT_MANAGER: 'console.roles.err_last',
    OPS_ROLE_REQUIRED: 'console.roles.err_required',
    NO_CHANGE: 'console.roles.err_nochange',
};

export function startRoles() {
    const root = document.getElementById('console-screen');
    let definitions = null;
    let expanded = false;
    const opsTable = h('div', { id: 'console-ops-roles' });

    function serviceTable() {
        return h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-roles', 'aria-labelledby': 'console-service-roles' },
            h('thead', {}, h('tr', {}, ['console.roles.col_role', 'console.roles.col_can', 'console.roles.col_cannot']
                .map((key) => h('th', { scope: 'col' }, t(key))))),
            h('tbody', {}, SERVICE_ROWS.map(([role, can, cannot]) => h('tr', {},
                h('th', { scope: 'row' }, t(role)), h('td', {}, t(can)), h('td', {}, t(cannot)))))));
    }

    function detail(role) {
        const menus = definitions.roles.find((r) => r.key === role)?.menus || [];
        return h('tr', { class: 'cs-roles__detail', dataset: { detail: role } }, h('td', { colspan: 3 },
            h('p', {}, t('console.roles.detail_menus', { menus: menus.map((m) => t(MENU_LABEL[m])).join(', ') })),
            ROLE_ADDS[role] ? h('p', {}, t(ROLE_ADDS[role])) : null));
    }

    function renderOps() {
        const rows = [];
        for (const [role, label, base, extra] of OPS_ROWS) {
            rows.push(h('tr', { dataset: role ? { role } : {} },
                h('th', { scope: 'row' }, t(label)), h('td', {}, t(base)), h('td', {}, t(extra))));
            if (expanded && role) rows.push(detail(role));
        }
        opsTable.replaceChildren(h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-roles', 'aria-labelledby': 'console-ops-roles-title' },
            h('thead', {}, h('tr', {}, ['console.roles.col_role', 'console.roles.col_base', 'console.roles.col_extra']
                .map((key) => h('th', { scope: 'col' }, t(key))))),
            h('tbody', {}, rows))));
    }

    const extrasBox = h('div', { class: 'cs-extras' },
        h('p', { class: 'cs-extras__label' }, t('console.roles.extras')),
        h('ul', { class: 'cs-extras__list' }, Object.values(EXTRA_LABEL).map((key) => h('li', { class: 'cs-tag' }, t(key)))));

    const detailToggle = h('button', {
        type: 'button', class: 'cs-link', 'aria-expanded': 'false', 'aria-controls': 'console-ops-roles',
        onclick: () => {
            expanded = !expanded;
            detailToggle.setAttribute('aria-expanded', String(expanded));
            renderOps();
        },
    }, linkLabel(t('console.roles.detail_link')));

    async function load() {
        loading(root);
        try {
            definitions = await api('GET', '/roles');
        } catch (error) {
            if (error.status === 401) return;
            failed(root, t('console.roles.error'), load);
            return;
        }
        renderOps();
        const end = h('div', { class: 'cs-bar__end' },
            definitions.canEdit ? textLink(t('console.roles.users_link'), page('/console/accounts')) : null,
            detailToggle);
        ready(root,
            banner('info', t('console.roles.banner_title'), t('console.roles.banner_body')),
            h('div', { class: 'cs-tiles' },
                tile('console.roles.tile_accounts', 'console.roles.tile_accounts_value', 'console.roles.tile_accounts_note'),
                tile('console.roles.tile_policy', 'console.roles.tile_policy_value', 'console.roles.tile_policy_note'),
                tile('console.roles.tile_system', 'console.roles.tile_system_value', 'console.roles.tile_system_note')),
            h('h2', { class: 'cs-section-title', id: 'console-service-roles' }, t('console.roles.service_title')),
            serviceTable(),
            h('h2', { class: 'cs-section-title', id: 'console-ops-roles-title' }, t('console.roles.ops_title')),
            opsTable,
            extrasBox,
            definitions.canEdit ? editor(definitions) : null,
            h('div', { class: 'cs-bar' }, end));
    }

    load();
}

function tile(label, value, note) {
    return h('div', { class: 'cs-tile' },
        h('p', { class: 'cs-tile__label' }, t(label)),
        h('p', { class: 'cs-tile__value' }, t(value)),
        h('p', { class: 'cs-tile__note' }, t(note)));
}

/** 사용자별 운영 역할(계정관리자). 고른 사용자의 운영 역할 5종과 추가 권한 7종, 사유 */
function editor(definitions) {
    const results = h('div', { class: 'cs-role-results' });
    const panel = h('div', { class: 'cs-role-panel', id: 'console-role-editor' });
    const search = h('input', {
        class: 'cs-input', type: 'search', name: 'q', maxlength: 80,
        placeholder: t('console.roles.search_placeholder'), 'aria-label': t('console.roles.search_placeholder'),
    });
    const form = h('form', { class: 'cs-toolbar', role: 'search', onsubmit: async (event) => {
        event.preventDefault();
        const q = search.value.trim();
        if (!q) return;
        loading(results);
        try {
            const data = await api('GET', `/users?${new URLSearchParams({ q, role: 'all', filter: 'all' })}`);
            const users = data.users.slice(0, 10);
            ready(results, users.length
                ? h('ul', { class: 'cs-role-results__list' }, users.map((user) => h('li', {},
                    h('span', {}, `${user.name} (${user.loginId})`, user.dept ? ` · ${user.dept}` : ''),
                    button(t('console.roles.pick'), 'secondary', 'xs', { onclick: () => open(user.userRef), dataset: { pick: user.userRef } }))))
                : h('p', { class: 'cs-state' }, t('console.roles.search_empty')));
        } catch (error) {
            if (error.status === 401) return;
            failed(results, t('console.roles.error'), () => form.requestSubmit());
        }
    } }, search, h('button', { type: 'submit', class: 'cs-btn cs-btn--secondary cs-btn--md' }, t('console.roles.search')));

    async function open(userRef) {
        loading(panel);
        try {
            show(await api('GET', `/roles/users/${encodeURIComponent(userRef)}`));
        } catch (error) {
            if (error.status === 401) return;
            failed(panel, t('console.roles.error'), () => open(userRef));
        }
    }

    function show(user) {
        const ops = new Set(user.opsRoles);
        const extras = new Set(user.extraPermissions);
        const reason = h('input', { class: 'cs-input', name: 'reason', maxlength: 200, id: 'console-role-reason' });
        const error = h('p', { class: 'cs-error', role: 'alert', hidden: true });
        const warning = banner('warning', t('console.roles.conflict_title'), t('console.roles.conflict_body'), { hidden: true });
        const apply = button(t('console.roles.apply'), 'primary', 'md', { disabled: true, dataset: { action: 'apply-roles' } });
        const locked = user.self;

        const opsBoxes = definitions.roles.map(({ key }) => {
            const adding = !ops.has(key);
            const input = h('input', {
                type: 'checkbox', name: 'opsRoles', value: key, checked: ops.has(key),
                disabled: locked || (adding && !user.dualAllowed),
            });
            return h('label', { class: 'cs-option' }, input, t(`console.ops.${key}`));
        });
        const extraBoxes = definitions.extras.map(({ key }) => h('label', { class: 'cs-option' },
            h('input', { type: 'checkbox', name: 'extraPermissions', value: key, checked: extras.has(key), disabled: locked }),
            t(EXTRA_LABEL[key])));

        function chosen(name) {
            return [...panel.querySelectorAll(`input[name="${name}"]:checked`)].map((n) => n.value);
        }

        function sync() {
            const nowOps = new Set(chosen('opsRoles'));
            for (const label of extraBoxes) {
                const input = label.querySelector('input');
                const base = definitions.extras.find((e) => e.key === input.value).base;
                if (!nowOps.has(base)) input.checked = false;
                input.disabled = locked || !nowOps.has(base);
            }
            const nowExtras = new Set(chosen('extraPermissions'));
            const held = new Set([...nowOps, ...nowExtras]);
            warning.hidden = !definitions.conflictPairs.some((pair) => pair.every((name) => held.has(name)));
            const changed = [...nowOps].sort().join() !== [...ops].sort().join()
                || [...nowExtras].sort().join() !== [...extras].sort().join();
            apply.disabled = locked || !changed || !reason.value.trim();
        }

        apply.addEventListener('click', async () => {
            apply.disabled = true;
            error.hidden = true;
            try {
                const saved = await api('PUT', `/roles/users/${encodeURIComponent(user.userRef)}`, {
                    opsRoles: chosen('opsRoles'), extraPermissions: chosen('extraPermissions'),
                    reason: reason.value.trim(), expectedVersion: user.version, requestId: requestId(),
                });
                toast(t('console.roles.saved', { name: user.name }));
                show(saved);
            } catch (failure) {
                if (failure.status === 401) return;
                error.textContent = t(ERRORS[failure.code] || 'console.roles.err_general');
                error.hidden = false;
                apply.disabled = false;
            }
        });
        panel.addEventListener('change', sync);
        reason.addEventListener('input', sync);

        ready(panel,
            h('p', { class: 'cs-role-panel__who' }, `${user.name} (${user.loginId})`, user.service ? ` · ${user.service}` : ''),
            locked ? h('p', { class: 'cs-help' }, t('console.roles.err_self')) : null,
            !user.dualAllowed ? h('p', { class: 'cs-help' }, t('console.roles.dual_off')) : null,
            h('fieldset', { class: 'cs-field' }, h('legend', {}, t('console.roles.ops_label')), h('div', { class: 'cs-options' }, opsBoxes)),
            h('fieldset', { class: 'cs-field' }, h('legend', {}, t('console.roles.extras_label')),
                h('div', { class: 'cs-options cs-options--wrap' }, extraBoxes),
                h('p', { class: 'cs-help' }, t('console.roles.extras_help'))),
            warning,
            h('div', { class: 'cs-field' }, h('label', { for: 'console-role-reason' }, t('console.roles.reason')), reason),
            error,
            h('div', { class: 'cs-bar__end' }, apply));
        sync();
    }

    return h('section', { class: 'cs-role-editor', 'aria-labelledby': 'console-role-editor-title' },
        h('h2', { class: 'cs-section-title', id: 'console-role-editor-title' }, t('console.roles.editor_title')),
        h('p', { class: 'cs-help' }, t('console.roles.editor_help')),
        form, results, panel);
}
