/**
 * ADM 02.02 사용자 권한 편집
 *
 * 바꾼 값은 [변경 내용 확인] → 대화상자 [적용] 때 한 번에 보낸다(담당 교수 지정 포함).
 * 서버가 그 사용자의 다음 요청부터 새 권한으로 검사한다. 버전이 다르면 409 로 다시 불러온다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { showTempPassword } from './account-new.js';
import { badge, banner, button, dayAfter, dialog, failed, flash, formatDate, h, loading, present, ready, textLink } from './ui.js';

const ROLES = [
    ['clinician', 'console.role.clinician'],
    ['support', 'console.role.support'],
    ['intake', 'console.role.intake'],
];
const POSITIONS = [
    ['SPECIALIST', 'console.position.specialist'],
    ['RESIDENT', 'console.position.resident'],
];
const SUP_STATE = {
    active: ['console.edit.sup_active', 'success'],
    ending: ['console.edit.sup_ending', 'warning'],
    ended: ['console.edit.sup_ended', 'neutral'],
};
const ERRORS = {
    SUPERVISOR_END_DATE: 'console.edit.end_date_range',
    SUPERVISOR_SELF: 'console.edit.supervisor_self',
    SUPERVISOR_NOT_ELIGIBLE: 'console.edit.supervisor_ineligible',
    LAST_ACCOUNT_MANAGER: 'console.edit.last_manager',
    SELF_PERMISSION_CHANGE: 'console.edit.self',
    DUAL_ROLE_DISABLED: 'console.edit.dual_off',
    OPS_ACCOUNT_RECOVERY: 'console.edit.ops_recovery',
    SELF_ACTION_NOT_ALLOWED: 'console.edit.security_self',
    NOT_LOCKED: 'console.edit.not_locked',
};
// 02.02 ⑤-7 계정 보안 버튼을 쓸 수 없는 이유의 보조 문구
const SECURITY_HELP = {
    SELF: 'console.edit.security_self',
    NOT_LOCKED: 'console.edit.not_locked',
    OPS_ACCOUNT: 'console.edit.ops_recovery',
};

function yesNo(value) {
    return t(value ? 'console.approve.yes' : 'console.approve.no');
}

function needsSupervisor(form) {
    return form.role === 'support' || (form.role === 'clinician' && form.position === 'RESIDENT');
}

function radioRow(name, options, checked, onchange, disabled = false) {
    return h('div', { class: 'cs-options cs-options--grid', role: 'radiogroup' }, options.map(([value, key]) => h('label', { class: 'cs-option' },
        h('input', { type: 'radio', name, value, checked: value === checked, disabled, onchange: () => onchange(value) }), t(key))));
}

export function startAccountEdit() {
    const root = document.getElementById('console-screen');
    const userRef = decodeURIComponent(location.pathname.split('/').pop());
    let user = null;
    let form = null;
    let notice = null;

    async function load() {
        loading(root);
        try {
            user = await api('GET', `/users/${encodeURIComponent(userRef)}`);
            form = initial(user);
            render();
        } catch (error) {
            if (error.status === 401) return;
            failed(root, t(error.status === 404 ? 'console.edit.not_found' : 'console.edit.error'), error.status === 404 ? null : load);
        }
    }

    function initial(data) {
        const exception = data.approveException;
        return {
            role: data.role,
            position: data.clinicalRank,
            approveMode: exception ? 'exception' : 'default',
            approveValue: exception ? exception.value : !data.approveDefault,
            reason: exception ? exception.reason : '',
            supervisors: data.supervisorList.map((s) => ({ ...s })),
            dualConsole: data.scopes.dualConsole,
            deptIntakeView: data.scopes.deptIntakeView,
        };
    }

    function changes() {
        const base = initial(user);
        let n = 0;
        if (form.role !== base.role) n += 1;
        if (form.role === 'clinician' && form.position !== base.position) n += 1;
        const approve = (f) => (f.role === 'clinician' && f.approveMode === 'exception' ? `${f.approveValue}|${f.reason.trim()}` : '');
        if (approve(form) !== approve(base)) n += 1;
        const key = (list) => new Map(list.filter((s) => !s.removed).map((s) => [s.supervisorRef, s.endsOn]));
        const before = key(base.supervisors);
        const after = needsSupervisor(form) ? key(form.supervisors) : new Map();
        for (const [ref, ends] of after) if (before.get(ref) !== ends) n += 1;
        for (const ref of before.keys()) if (!after.has(ref)) n += 1;
        if (form.dualConsole !== base.dualConsole) n += 1;
        if (form.deptIntakeView !== base.deptIntakeView) n += 1;
        return n;
    }

    function payload() {
        const body = {
            scopes: { dualConsole: form.dualConsole, deptIntakeView: form.deptIntakeView },
            supervisors: needsSupervisor(form)
                ? form.supervisors.filter((s) => !s.removed).map((s) => ({ supervisorRef: s.supervisorRef, endsOn: s.endsOn }))
                : [],
            expectedVersion: user.version,
            requestId: requestId(),
        };
        if (user.role !== 'none') body.role = form.role;
        if (form.role === 'clinician') {
            body.position = form.position;
            if (form.approveMode === 'exception') body.approveException = { value: form.approveValue, reason: form.reason.trim() };
        }
        return body;
    }

    function tiles() {
        const meta = t('console.edit.account_meta', { dept: user.dept || '–', login: user.loginId });
        const approveLine = user.role === 'clinician'
            ? t(user.approve.isException ? 'console.edit.approve_exception' : 'console.edit.approve_default', { value: yesNo(user.approve.value) })
            : user.role === 'support' ? t('console.edit.approve_fixed') : '';
        const scope = {
            own: [t('console.edit.scope_own'), t('console.edit.scope_own_note')],
            supervisors: [t('console.edit.scope_supervisors', { n: user.supervisors.count }), t('console.edit.scope_supervisors_note')],
            own_intake: [t('console.edit.scope_intake'), ''],
            none: ['–', ''],
        }[user.scope];
        const dualBlocked = user.role !== 'none' && user.opsRoles.length && !user.settings.dualRoleConsole;
        return h('div', {},
            h('div', { class: 'cs-tiles' },
                h('div', { class: 'cs-tile' },
                    h('p', { class: 'cs-tile__label' }, t('console.edit.tile_account')),
                    h('p', { class: 'cs-tile__value' }, user.name, badge(user.statusText, user.statusTone)),
                    h('p', { class: 'cs-tile__note' }, meta)),
                h('div', { class: 'cs-tile' },
                    h('p', { class: 'cs-tile__label' }, t('console.edit.tile_role')),
                    h('p', { class: 'cs-tile__value' }, user.serviceText || user.roleText),
                    h('p', { class: 'cs-tile__note' }, approveLine)),
                h('div', { class: 'cs-tile' },
                    h('p', { class: 'cs-tile__label' }, t('console.edit.tile_scope')),
                    h('p', { class: 'cs-tile__value' }, scope[0]),
                    h('p', { class: 'cs-tile__note' }, scope[1]))),
            dualBlocked ? h('p', { class: 'cs-notice cs-notice--warning', role: 'status' }, t('console.edit.dual_off')) : null);
    }

    /** ⑤-4 담당 교수 지정: 권한 설정 표 아래 따로 둔 목록(전공의 화면 B, 진료지원 화면 C) */
    function supervisorSection(rerender) {
        const live = form.supervisors.filter((s) => !s.removed)
            .sort((a, b) => (a.name || '').localeCompare(b.name || '', 'ko'));
        const lines = live.map((s) => {
            const [label, tone] = SUP_STATE[s.state] || SUP_STATE.active;
            return h('li', { class: 'cs-sup', dataset: { supervisorRef: s.supervisorRef } },
                h('span', { class: 'cs-sup__name' }, t('console.edit.sup_line', { name: s.name || '–', dept: s.dept || '–' })),
                h('span', { class: 'cs-sup__end' },
                    h('span', {}, t('console.edit.sup_until', { date: formatDate(s.endsOn) })),
                    badge(t(label), tone),
                    s.suspended ? badge(t('console.status.suspended'), 'error') : null,
                    button(t('console.edit.sup_change'), 'secondary', 'xs', { onclick: () => askEndDate(s, rerender) }),
                    button(t('console.edit.sup_remove'), 'secondary', 'xs', { onclick: () => {
                        if (s.isNew) form.supervisors = form.supervisors.filter((x) => x !== s);
                        else s.removed = true;
                        rerender();
                    } })));
        });
        return h('section', { 'aria-labelledby': 'console-sup-title' },
            h('h2', { class: 'cs-section-title', id: 'console-sup-title' }, t('console.edit.row_supervisors')),
            lines.length ? h('ul', { class: 'cs-sup-list' }, lines) : h('p', { class: 'cs-warn' }, t('console.edit.sup_none')),
            h('div', { class: 'cs-sup-add' }, button(t('console.edit.sup_add'), 'secondary', 'sm', { onclick: () => addSupervisor(rerender) })));
    }

    function dateInput(value) {
        return h('input', {
            class: 'cs-input', type: 'date', name: 'endsOn', required: true, value: value || '',
            min: dayAfter(1), max: dayAfter(user.settings.supervisionMaxDays),
        });
    }

    function validDate(value) {
        return value && value >= dayAfter(1) && value <= dayAfter(user.settings.supervisionMaxDays);
    }

    function askEndDate(line, rerender) {
        const input = dateInput(line.endsOn);
        const error = h('p', { class: 'cs-error', role: 'alert', hidden: true }, t('console.edit.end_date_range'));
        dialog({
            title: t('console.edit.sup_change'),
            body: [h('label', { class: 'cs-field' }, h('span', { class: 'cs-field__label' }, t('console.edit.add_end')), input), error],
            actions: [
                { label: t('console.common.cancel') },
                { label: t('console.edit.sup_change'), variant: 'primary', name: 'end-date-save', onclick: (close) => {
                    if (!validDate(input.value)) { error.hidden = false; input.setAttribute('aria-invalid', 'true'); return; }
                    line.endsOn = input.value;
                    line.state = 'active';
                    close();
                    rerender();
                } },
            ],
        });
    }

    async function addSupervisor(rerender) {
        const select = h('select', { class: 'cs-select', name: 'supervisorRef', required: true },
            h('option', { value: '' }, t('console.state.loading')));
        select.disabled = true;
        const input = dateInput('');
        const error = h('p', { class: 'cs-error', role: 'alert', hidden: true });
        dialog({
            title: t('console.edit.sup_add'),
            body: [
                h('label', { class: 'cs-field' }, h('span', { class: 'cs-field__label' }, t('console.edit.add_professor')), select),
                h('label', { class: 'cs-field' }, h('span', { class: 'cs-field__label' }, t('console.edit.add_end')), input),
                error,
            ],
            actions: [
                { label: t('console.common.cancel') },
                { label: t('console.edit.sup_add'), variant: 'primary', name: 'supervisor-add', onclick: (close) => {
                    const chosen = select.selectedOptions[0];
                    if (!select.value) { error.textContent = t('console.edit.add_pick'); error.hidden = false; return; }
                    if (select.value === user.userRef) { error.textContent = t('console.edit.supervisor_self'); error.hidden = false; return; }
                    if (!validDate(input.value)) { error.textContent = t('console.edit.end_date_range'); error.hidden = false; return; }
                    const removed = form.supervisors.find((s) => s.supervisorRef === select.value && s.removed);
                    if (removed) Object.assign(removed, { removed: false, endsOn: input.value, state: 'active' });
                    else form.supervisors.push({ supervisorRef: select.value, name: chosen.dataset.name, dept: chosen.dataset.dept, endsOn: input.value, state: 'active', suspended: false, isNew: true });
                    close();
                    rerender();
                } },
            ],
        });
        try {
            const data = await api('GET', '/staff');
            const taken = new Set(form.supervisors.filter((s) => !s.removed).map((s) => s.supervisorRef));
            const choices = data.staff.filter((s) => s.userRef !== user.userRef && !taken.has(s.userRef));
            select.replaceChildren(
                h('option', { value: '' }, t(choices.length ? 'console.edit.add_pick' : 'console.edit.add_none')),
                ...choices.map((s) => h('option', { value: s.userRef, dataset: { name: s.name, dept: s.dept || '' } }, `${s.name} | ${s.dept || '–'}`)));
            select.disabled = !choices.length;
        } catch {
            error.textContent = t('console.state.error');
            error.hidden = false;
        }
    }

    function settingsTable(rerender) {
        const service = user.role !== 'none';
        const rows = [];
        const row = (label, ...cells) => h('tr', {}, h('th', { scope: 'row' }, label), h('td', {}, ...cells));
        if (service) {
            rows.push(row(t('console.edit.row_role'), radioRow('role', ROLES, form.role, (value) => {
                form.role = value;
                if (value === 'clinician' && !form.position) form.position = 'SPECIALIST';
                rerender();
            })));
        } else {
            rows.push(row(t('console.edit.row_role'), user.roleText));
        }
        if (form.role === 'clinician') {
            const residentLinks = user.supervisorList.length;
            rows.push(row(t('console.edit.row_position'),
                radioRow('position', POSITIONS, form.position, (value) => { form.position = value; rerender(); }),
                user.clinicalRank === 'RESIDENT' && form.position === 'SPECIALIST' && residentLinks
                    ? h('p', { class: 'cs-warn' }, t('console.edit.position_change', { n: residentLinks })) : null));
            const fallback = form.position === user.clinicalRank && user.approveDefault !== null
                ? user.approveDefault
                : form.position === 'SPECIALIST';
            const reason = h('input', {
                class: 'cs-input', name: 'reason', maxlength: 200, value: form.reason,
                placeholder: t('console.edit.reason'), 'aria-label': t('console.edit.reason'),
                oninput: (event) => { form.reason = event.target.value; refreshBar(); },
            });
            rows.push(row(t('console.edit.row_approve'),
                h('div', { class: 'cs-options cs-options--grid', role: 'radiogroup' },
                    h('label', { class: 'cs-option' }, h('input', { type: 'radio', name: 'approveMode', value: 'default', checked: form.approveMode === 'default',
                        onchange: () => { form.approveMode = 'default'; rerender(); } }), t('console.edit.approve_follow', { value: yesNo(fallback) })),
                    h('label', { class: 'cs-option' }, h('input', { type: 'radio', name: 'approveMode', value: 'exception', checked: form.approveMode === 'exception',
                        onchange: () => { form.approveMode = 'exception'; form.approveValue = !fallback; rerender(); } }), t('console.edit.approve_set'))),
                form.approveMode === 'exception' ? [
                    h('div', { class: 'cs-options cs-options--grid', role: 'radiogroup' },
                        [[true, 'console.approve.yes'], [false, 'console.approve.no']].map(([value, key]) => h('label', { class: 'cs-option' },
                            h('input', { type: 'radio', name: 'approveValue', value: String(value), checked: form.approveValue === value,
                                onchange: () => { form.approveValue = value; rerender(); } }), t(key)))),
                    h('p', { class: 'cs-help' }, t('console.edit.approve_text', { default: yesNo(fallback), value: yesNo(form.approveValue) })),
                    reason,
                    form.reason.trim() ? null : h('p', { class: 'cs-warn', id: 'console-reason-needed' }, t('console.edit.reason_needed')),
                ] : null));
        }
        if (service) {
            // ⑤-5 병원 설정(03.10 ⑤)이 사용일 때만 고를 수 있음
            const allowed = user.settings.dualRoleConsole;
            rows.push(row(t('console.edit.row_dual'),
                radioRow('dualConsole', [[true, 'console.edit.allow'], [false, 'console.edit.deny']].map(([v, k]) => [String(v), k]),
                    String(form.dualConsole), (value) => { form.dualConsole = value === 'true'; rerender(); }, !allowed),
                user.settings.dualRoleConsole ? null : [
                    h('p', { class: 'cs-warn' }, t('console.edit.dual_off')),
                    textLink(t('console.edit.settings_link'), page('/console/settings')),
                ]));
        }
        // ⑤-7 계정 보안: 바로 실행하고 [변경 내용 확인]과 따로 동작한다
        rows.push(security());
        if (service) {
            // ⑤-6 부서 문서 접수 건 조회 행은 두지 않는다(D-04)
            // 진료지원은 v1.0 에서 늘 허용 안 함(03.03a ②)
            rows.push(row(t('console.edit.row_output'),
                h('span', { class: 'cs-muted' }, t(form.role === 'support' ? 'console.edit.output_support' : 'console.edit.output_value'))));
        }
        return h('section', { 'aria-labelledby': 'console-settings-title' },
            h('h2', { class: 'cs-section-title', id: 'console-settings-title' }, t('console.edit.table')),
            h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-settings', 'aria-labelledby': 'console-settings-title' },
                h('tbody', {}, rows))));
    }

    let review = null;

    function refreshBar() {
        if (!review) return;
        const blocked = user.self
            || (form.role === 'clinician' && form.approveMode === 'exception' && !form.reason.trim())
            || changes() === 0;
        review.disabled = blocked;
    }

    function security() {
        const send = async (path, reason) => {
            try {
                const data = await api('POST', `/users/${encodeURIComponent(user.userRef)}/${path}`, { expectedVersion: user.version, requestId: requestId(), reason });
                if (data.tempSecret) {
                    const hours = Math.round((new Date(data.tempSecretExpiresAt).getTime() - Date.now()) / 3600000);
                    showTempPassword({
                        title: t('console.edit.reissue'),
                        name: user.name, loginId: user.loginId,
                        secret: data.tempSecret, expiresAt: data.tempSecretExpiresAt, hours,
                        actions: [{ label: t('console.common.confirm'), variant: 'primary', name: 'secret-done', onclick: (close) => { close(); load(); } }],
                    });
                    data.tempSecret = null;
                } else {
                    flash(t('console.edit.unlocked'));
                    load();
                }
            } catch (error) {
                show(ERRORS[error.code] || (error.code === 'VERSION_CONFLICT' ? 'console.edit.conflict' : 'console.state.error'));
            }
        };
        // 확인 대화상자에서 사유 필수, 실행하면 바로 적용하고 감사 기록에 남긴다
        const ask = (path, title, bodyKey, placeholderKey) => () => {
            const reason = h('textarea', { class: 'cs-input cs-input--area', id: 'console-recovery-reason', maxlength: 200, rows: 3, placeholder: t(placeholderKey) });
            const error = h('p', { class: 'cs-error', role: 'alert', hidden: true }, t('console.edit.reason_required'));
            dialog({
                title,
                body: [
                    h('p', {}, t(bodyKey, { name: user.name })),
                    h('label', { class: 'cs-field__label', for: 'console-recovery-reason' }, t('console.edit.security_reason')),
                    reason,
                    error,
                ],
                actions: [
                    { label: t('console.common.cancel') },
                    { label: title, variant: 'primary', name: path, onclick: (close) => {
                        const value = reason.value.trim();
                        if (!value) { error.hidden = false; reason.focus(); return; }
                        close();
                        send(path, value);
                    } },
                ],
            });
        };
        const { unlock, reissue } = user.security;
        const help = [...new Set([unlock.reason, reissue.reason])]
            .filter((reason) => SECURITY_HELP[reason])
            .map((reason) => h('p', { class: 'cs-help', 'data-reason': reason }, t(SECURITY_HELP[reason])));
        return h('tr', { id: 'console-security' }, h('th', { scope: 'row' }, t('console.edit.row_security')), h('td', {},
            h('div', { class: 'cs-security-actions' },
                button(t('console.edit.unlock'), 'secondary', 'xs', { disabled: !unlock.enabled, dataset: { action: 'unlock' },
                    onclick: ask('unlock', t('console.edit.unlock'), 'console.edit.unlock_body', 'console.edit.unlock_placeholder') }),
                button(t('console.edit.reissue'), 'secondary', 'xs', { disabled: !reissue.enabled, dataset: { action: 'reissue' },
                    onclick: ask('reissue', t('console.edit.reissue'), 'console.edit.reissue_body', 'console.edit.reissue_placeholder') })),
            ...help));
    }

    function show(key, reload = false) {
        notice.replaceChildren(...present([h('span', {}, t(key)),
            reload ? button(t('console.edit.reload'), 'secondary', 'sm', { onclick: load }) : null]));
        notice.hidden = false;
        notice.focus();
    }

    function confirmChanges() {
        const n = changes();
        const removedBySpecialist = user.clinicalRank === 'RESIDENT' && form.role === 'clinician' && form.position === 'SPECIALIST'
            ? user.supervisorList.length : 0;
        dialog({
            title: t('console.edit.review'),
            body: [
                h('p', {}, t('console.edit.confirm_body', { name: user.name, n })),
                removedBySpecialist ? h('p', { class: 'cs-warn' }, t('console.edit.position_change', { n: removedBySpecialist })) : null,
            ],
            actions: [
                { label: t('console.common.cancel') },
                { label: t('console.edit.apply'), variant: 'primary', name: 'apply', onclick: async (close) => {
                    try {
                        await api('PUT', `/users/${encodeURIComponent(user.userRef)}`, payload());
                        close();
                        flash(t('console.accounts.applied', { name: user.name }));
                        location.assign(page('/console/accounts'));
                    } catch (error) {
                        close();
                        if (error.status === 401) return;
                        if (error.code === 'VERSION_CONFLICT') show('console.edit.conflict', true);
                        else show(ERRORS[error.code] || 'console.state.error');
                    }
                } },
            ],
        });
    }

    function render() {
        notice = h('div', { class: 'cs-notice cs-notice--warning', role: 'alert', tabindex: -1, hidden: true });
        const holder = h('div', {});
        const rerender = () => {
            ready(holder, settingsTable(rerender), needsSupervisor(form) ? supervisorSection(rerender) : null);
            refreshBar();
        };
        review = h('button', { type: 'button', class: 'cs-btn cs-btn--primary cs-btn--md', disabled: true, onclick: confirmChanges }, t('console.edit.review'));
        const bar = h('div', { class: 'cs-bar' },
            h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: page('/console/access-stop', { user: user.userRef }) }, t('console.edit.stop')),
            h('div', { class: 'cs-bar__end' },
                h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: page('/console/accounts') }, t('console.common.cancel')),
                review));
        ready(root,
            banner('info', t('console.edit.banner_title'), t('console.edit.banner_body')),
            notice,
            user.self ? h('p', { class: 'cs-notice cs-notice--warning', role: 'status' }, t('console.edit.self')) : null,
            tiles(),
            holder,
            bar);
        rerender();
    }

    load();
}
