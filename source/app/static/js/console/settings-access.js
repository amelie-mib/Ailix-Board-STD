/**
 * ADM 03.02 접근 범위와 환자 확인
 *
 * 바꿀 수 있는 것은 ⑬ 진료지원 환자 확인과 ⑩ 대리 접수뿐이다. 부서 공유와 환자 확인 규칙은 고정이다.
 * 자동 인입을 켠 병원은 대리 접수를 끌 수 없다(서버가 422 DELEGATION_REQUIRED).
 */

import { t } from '../i18n.js';
import { autosave, settle } from './draft-autosave.js';
import { api, page, requestId } from './http.js';
import { button, failed, flash, forbidden, h, loading, ready, showFlash } from './ui.js';
import { bool, copy, fixed, guardLeave, problemText, radios, readonlyNote, row, same, stateBanner, table, tiles } from './policy-ui.js';

const FIELDS = ['roleCheck', 'delegation'];

export function startSettingsAccess() {
    const root = document.getElementById('console-screen');
    let view = null;
    let form = null;
    let notice = null;

    const dirty = () => Boolean(view && form) && FIELDS.some((k) => !same(form[k], view.value[k]));
    const go = guardLeave(dirty);
    // 00.03 ⑥ 설정 초안 자동 저장(K-16)
    autosave({ dirty, ready: () => Boolean(view && view.can.edit), save: () => save(null) });

    async function load() {
        loading(root);
        try {
            view = await api('GET', '/settings/access');
        } catch (error) {
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.policy.err_load'), load);
            return;
        }
        form = copy(view.value);
        notice = null;
        render();
        showFlash();
    }

    const changed = (key) => !same(form[key], view.applied[key]);

    function settingsRows() {
        const off = !view.can.edit;
        return [
            row(t('console.scope.dept_share'), null, fixed(t('console.scope.dept_share_value')), { key: 'deptShare' }),
            row(t('console.scope.entry_check'), null, fixed(t('console.scope.entry_check_value')), { key: 'patientCheck' }),
            row(t('console.scope.add_check'), t('console.scope.check_help'), fixed(t('console.scope.add_check_value')), { key: 'addCheck' }),
            row(t('console.scope.role_check'), null,
                radios('roleCheck', [['ALLOW', t('console.scope.allow_default')], ['DENY', t('console.scope.deny')]], form.roleCheck,
                    (v) => { form.roleCheck = v; render(); }, { disabled: off, label: t('console.scope.role_check') }),
                { changed: changed('roleCheck'), key: 'roleCheck' }),
            row(t('console.scope.target'), null, h('p', { class: 'cs-muted' }, t('console.scope.target_value')), { key: 'target' }),
            row(t('console.scope.delegation'), t('console.scope.delegation_desc'), [
                radios('delegation', [[true, t('console.policy.use')], [false, t('console.policy.no_use')]], form.delegation,
                    (v) => { form.delegation = bool(v); render(); }, { disabled: off || (view.autoIntake && form.delegation), label: t('console.scope.delegation') }),
                view.autoIntake ? h('span', { class: 'cs-help' }, t('console.scope.err_delegation')) : null,
            ], { changed: changed('delegation'), key: 'delegation' }),
        ];
    }

    function rolesTable() {
        const rows = [
            ['console.scope.role_specialist', 'console.scope.sees_specialist', 'console.scope.where_specialist'],
            ['console.scope.role_resident', 'console.scope.sees_resident', 'console.scope.where_resident'],
            ['console.scope.role_support', 'console.scope.sees_support', 'console.scope.where_support'],
            ['console.scope.role_intake', 'console.scope.sees_intake', 'console.scope.where_intake'],
        ];
        return h('section', { 'aria-labelledby': 'console-scope-roles' },
            h('h2', { class: 'cs-section-title', id: 'console-scope-roles' }, t('console.scope.section_roles')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-table--compact', id: 'console-scope-roles-table', 'aria-labelledby': 'console-scope-roles' },
                h('thead', {}, h('tr', {},
                    h('th', { scope: 'col' }, t('console.scope.col_role')),
                    h('th', { scope: 'col' }, t('console.scope.col_sees')),
                    h('th', { scope: 'col' }, t('console.scope.col_where')))),
                h('tbody', {}, rows.map(([role, sees, where]) => h('tr', {},
                    h('th', { scope: 'row', class: 'cs-nowrap' }, t(role)),
                    h('td', {}, t(sees)),
                    h('td', {}, t(where))))))));
    }

    async function save(trigger) {
        if (trigger) trigger.disabled = true;
        try {
            view = await api('PUT', '/settings/access', {
                accessScope: 'OWN',
                deptShare: false,
                patientCheck: 'REQUIRED',
                delegation: form.delegation,
                roleCheck: form.roleCheck,
                expectedVersion: view.version,
                requestId: requestId(),
            });
            notice = null;
            if (!trigger) {
                settle(root, render, dirty);
                return;
            }
            form = copy(view.value);
            flash(t('console.policy.saved'));
            render();
            showFlash();
        } catch (error) {
            notice = error.status === 409 ? t('console.scope.err_conflict') : problemText(error, t('console.policy.err_save'));
            if (trigger) render();
            else settle(root, render, dirty);
        }
    }

    function bottom() {
        if (!view.can.edit) return null;
        const items = [];
        if (view.can.apply) {
            items.push(button(t('console.policy.review_apply'), 'secondary', 'md', { 'data-action': 'review', onclick: () => go(page('/console/apply')) }));
        }
        items.push(button(t('console.policy.save'), 'primary', 'md', { 'data-action': 'save', disabled: !dirty(), onclick: (event) => save(event.currentTarget) }));
        return h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' }, items));
    }

    function render() {
        ready(root,
            stateBanner(view, { draft: t('console.scope.banner_draft') }),
            tiles([
                { key: 'scope', label: t('console.scope.tile_scope'), value: t('console.scope.tile_scope_value'), note: t('console.scope.tile_scope_note') },
                { key: 'share', label: t('console.scope.tile_share'), value: t('console.policy.no_use'), note: t('console.scope.tile_share_note') },
                { key: 'check', label: t('console.scope.tile_check'), value: t('console.scope.tile_check_value'), note: t('console.scope.tile_check_note') },
            ]),
            readonlyNote(view),
            table('console-scope-items', t('console.scope.section_items'), settingsRows(), 'cs-settings--intake'),
            rolesTable(),
            notice ? h('p', { class: 'cs-help cs-help--warn', role: 'alert', id: 'console-policy-error' }, notice) : null,
            bottom());
    }

    load();
}
