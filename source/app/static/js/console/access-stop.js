/**
 * ADM 02.03 접근 중지와 로그인 종료
 *
 * 확인 전 → 처리 중 → 중지 완료. 완료하면 재지정 대기 접수 건이 있을 때 02.06, 없으면 02.01 로 가고
 * 완료 알림을 띄운다. 접근 중지는 계정만 막고 환자 문서와 접수 건은 지우지 않는다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { failed, flash, formatTime, h, icon, loading, ready, textLink } from './ui.js';

const REASONS = {
    DEPARTURE: 'console.stop.reason_departure',
    LEAVE: 'console.stop.reason_leave',
    ROLE_CHANGE: 'console.stop.reason_role_change',
    SECURITY: 'console.stop.reason_security',
    OTHER: 'console.stop.reason_other',
};

const BLOCKED = {
    SELF: 'console.stop.blocked_self',
    LAST_ACCOUNT_MANAGER: 'console.edit.last_manager',
};

const ERRORS = {
    SELF_SUSPEND: 'console.stop.blocked_self',
    LAST_ACCOUNT_MANAGER: 'console.edit.last_manager',
    ALREADY_SUSPENDED: 'console.stop.already',
    USER_NOT_FOUND: 'console.edit.not_found',
};

export function startAccessStop() {
    const root = document.getElementById('console-screen');
    const userRef = new URLSearchParams(location.search).get('user') || '';

    async function load() {
        if (!userRef) {
            failed(root, t('console.edit.not_found'));
            return;
        }
        loading(root);
        let user;
        try {
            user = await api('GET', `/users/${encodeURIComponent(userRef)}/access-stop`);
        } catch (error) {
            if (error.status === 401) return;
            failed(root, t(error.status === 404 ? 'console.edit.not_found' : 'console.stop.error'), error.status === 404 ? null : load);
            return;
        }
        render(user);
    }

    function render(user) {
        const stopped = user.status === 'SUSPENDED';
        const why = stopped ? 'console.stop.already' : BLOCKED[user.blocked];
        const notice = h('p', { class: 'cs-notice cs-notice--warning', role: 'alert', tabindex: -1, hidden: !why }, why ? t(why) : '');
        const select = h('select', { class: 'cs-select', id: 'console-stop-reason', name: 'reason', required: true, disabled: Boolean(why) },
            h('option', { value: '' }, t('console.stop.reason_choose')),
            user.reasons.map((code) => h('option', { value: code }, t(REASONS[code]))));
        const submit = h('button', { type: 'button', class: 'cs-btn cs-btn--primary cs-btn--md', disabled: true, dataset: { action: 'suspend' } }, t('console.edit.stop'));
        const cancel = h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: page(`/console/accounts/${encodeURIComponent(user.userRef)}`) }, t('console.common.cancel'));
        select.addEventListener('change', () => { submit.disabled = Boolean(why) || !select.value; });

        submit.addEventListener('click', async () => {
            submit.disabled = true;
            select.disabled = true;
            root.setAttribute('aria-busy', 'true');
            notice.hidden = true;
            try {
                const done = await api('POST', `/users/${encodeURIComponent(user.userRef)}/suspend`, {
                    reason: select.value, requestId: requestId(),
                });
                flash(done.pendingCases
                    ? t('console.stop.done_pending', { name: user.name, n: done.pendingCases })
                    : t('console.stop.done', { name: user.name }));
                location.assign(page(done.next));
            } catch (error) {
                root.removeAttribute('aria-busy');
                if (error.status === 401) return;
                notice.textContent = t(ERRORS[error.code] || 'console.state.error');
                notice.hidden = false;
                notice.focus();
                const final = ['SELF_SUSPEND', 'LAST_ACCOUNT_MANAGER', 'ALREADY_SUSPENDED', 'USER_NOT_FOUND'].includes(error.code);
                select.disabled = final;
                submit.disabled = final || !select.value;
            }
        });

        const who = [user.dept, user.roleLabel].filter(Boolean).join(' / ');
        const rows = [
            ['console.stop.check_login', t('console.stop.check_login_value')],
            ['console.stop.check_unsaved', t('console.stop.check_unsaved_value')],
            ['console.stop.check_jobs', t('console.stop.check_jobs_value')],
            ['console.stop.check_cases', [h('strong', {}, t('console.stop.check_cases_count', { n: user.pendingCases })), ' ',
                h('span', { class: 'cs-muted' }, t('console.stop.check_cases_value'))]],
        ];
        if (user.supervisees) rows.push(['console.stop.check_supervisees', t('console.stop.check_supervisees_value', { n: user.supervisees })]);

        ready(root,
            h('div', { class: 'cs-banner cs-banner--info cs-banner--line', role: 'status' },
                h('p', { class: 'cs-banner__title' }, icon('info'), t('console.stop.banner'))),
            notice,
            h('div', { class: 'cs-tiles' },
                tile(t('console.stop.tile_account'), user.name, who),
                tile(t('console.stop.tile_login'),
                    t(user.sessions.count ? 'console.stop.login_check' : 'console.stop.login_none'),
                    t('console.stop.login_checked', { time: formatTime(user.sessions.checkedAt) })),
                tile(t('console.stop.tile_jobs'), t('console.stop.jobs_value'), t('console.stop.jobs_note'))),
            h('h2', { class: 'cs-section-title' }, t('console.stop.check_title')),
            h('dl', { class: 'cs-dl cs-dl--table cs-dl--wide' }, rows.map(([label, value]) => h('div', {},
                h('dt', {}, t(label)), h('dd', {}, value)))),
            h('div', { class: 'cs-field cs-field--short' },
                h('label', { class: 'cs-field__label', for: 'console-stop-reason' }, t('console.stop.reason')), select),
            h('div', { class: 'cs-bar' },
                textLink(t('console.stop.reassign_link'), page('/console/reassign')),
                h('div', { class: 'cs-bar__end' }, cancel, submit)));
    }

    load();
}

function tile(label, value, note) {
    return h('div', { class: 'cs-tile' },
        h('p', { class: 'cs-tile__label' }, label),
        h('p', { class: 'cs-tile__value' }, value),
        h('p', { class: 'cs-tile__note' }, note));
}
