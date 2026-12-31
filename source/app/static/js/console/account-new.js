/**
 * ADM 02.05 계정 만들기
 *
 * 처음 쓸 비밀번호는 응답에 한 번만 온다. 대화상자를 닫으면 어디에도 남지 않는다.
 * 승인 권한은 여기서 정하지 않는다(진료 직위 기본값과 02.02 예외).
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { ROLE_KEYS } from './shell.js';
import { banner, button, dayAfter, dialog, failed, flash, formatTime, h, loading, ready, textLink } from './ui.js';

const LOGIN = /^[A-Za-z0-9._-]{3,64}$/;

/**
 * 02.05 화면 B 발급 완료 대화상자. 02.02 ⑤-7-2 다시 발급도 같은 대화상자를 쓴다.
 * 임시 비밀번호는 응답 한 번에만 오고 닫으면 다시 볼 수 없다. Esc 와 바깥 누름으로 닫히지 않는다.
 */
export function showTempPassword({ title, name, loginId, secret, expiresAt, hours, extra = [], actions = [] }) {
    const copy = button(t('console.temp.copy'), 'secondary', 'md', { dataset: { action: 'copy-secret' } });
    let timer = null;
    copy.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(secret);
        } catch {
            return;
        }
        copy.textContent = t('console.temp.copied');
        clearTimeout(timer);
        timer = setTimeout(() => { copy.textContent = t('console.temp.copy'); }, 2000);
    });
    const { box } = dialog({
        title,
        dismissible: false,
        body: [
            h('p', {}, t('console.temp.once')),
            h('div', { class: 'cs-temp' }, h('p', { id: 'console-temp-who' }, t('console.temp.who', { name, login: loginId })),
                h('p', {}, t('console.temp.value'), ' ', h('code', { class: 'cs-secret', id: 'console-temp-secret' }, secret)),
                h('p', { id: 'console-temp-until' }, t('console.temp.until', { time: formatTime(expiresAt), hours })),
                extra,
                h('p', { class: 'cs-help' }, t('console.temp.closed'))),
        ],
        actions,
    });
    // [임시 비밀번호 복사]는 왼쪽, [확인]은 오른쪽 끝(와이어 02.05 화면 B)
    box.querySelector('.cs-actions').prepend(copy);
}

const ROLES = [
    ['clinician', 'console.role.clinician'],
    ['support', 'console.role.support'],
    ['intake', 'console.role.intake'],
    ['ops', 'console.accounts.role_ops'],
];
const POSITIONS = [
    ['SPECIALIST', 'console.position.specialist'],
    ['RESIDENT', 'console.position.resident'],
];

function select(name, options, selected, attrs = {}) {
    return h('select', { class: 'cs-select', name, ...attrs },
        options.map(([value, key]) => h('option', { value, selected: value === selected }, t(key))));
}

function field(label, control, ...rest) {
    return h('label', { class: 'cs-field' }, h('span', { class: 'cs-field__label' }, label), control, ...rest);
}

export function startAccountNew() {
    const root = document.getElementById('console-screen');
    let form = null;
    const requestKey = requestId();

    async function load() {
        loading(root);
        try {
            form = await api('GET', '/user-form');
            render();
        } catch (error) {
            if (error.status === 401) return;
            failed(root, t('console.state.error'), load);
        }
    }

    function render() {
        const loginError = h('p', { class: 'cs-error', id: 'console-login-id-error', role: 'alert', hidden: true });
        const login = h('input', { class: 'cs-input', name: 'loginId', maxlength: 64, autocomplete: 'off', spellcheck: 'false',
            placeholder: t('console.new.login_placeholder'), required: true, 'aria-describedby': 'console-login-id-help console-login-id-error' });
        const name = h('input', { class: 'cs-input', name: 'name', maxlength: 80, required: true, placeholder: t('console.new.name_placeholder') });
        const role = select('role', ROLES, 'clinician');
        const opsBoxes = form.opsRoles.map((value) => h('label', { class: 'cs-option' },
            h('input', { type: 'checkbox', name: 'opsRoles', value }), t(ROLE_KEYS[value])));
        const opsField = h('fieldset', { class: 'cs-field cs-span-2', id: 'console-ops-roles' },
            h('legend', {}, t('console.new.ops_label')), h('div', { class: 'cs-options' }, opsBoxes));
        const validity = h('select', { class: 'cs-select', name: 'validUntil', required: true },
            h('option', { value: '' }, t('console.new.validity_placeholder')),
            form.validityDays.map((n) => h('option', { value: dayAfter(n) }, t('console.new.validity_days', { n }))));
        const dept = h('select', { class: 'cs-select', name: 'dept', 'aria-describedby': 'console-dept-help' },
            h('option', { value: '' }, t('console.new.dept_placeholder')),
            form.departments.map((value) => h('option', { value }, value)));
        const position = select('clinicalRank', POSITIONS, 'SPECIALIST', { id: 'console-position' });
        const general = h('p', { class: 'cs-error', role: 'alert', hidden: true });
        const submit = h('button', { type: 'submit', class: 'cs-btn cs-btn--primary cs-btn--md', disabled: true }, t('console.new.submit'));

        // 와이어 02.05 화면 A: 두 칸 배치(아이디 | 이름, 역할 | 유효기간, 소속 | 진료 직위)
        const node = h('form', { class: 'cs-form cs-form--grid', id: 'console-new', novalidate: true },
            field(t('console.new.login_label'), login,
                h('p', { class: 'cs-help', id: 'console-login-id-help' }, t('console.new.login_help')), loginError),
            field(t('console.new.name_label'), name),
            field(t('console.new.role_label'), role),
            field(t('console.new.validity_label'), validity),
            field(t('console.new.dept_label'), dept, h('p', { class: 'cs-help', id: 'console-dept-help' }, t('console.new.dept_help'))),
            field(t('console.new.position_label'), position),
            opsField,
            banner('neutral', t('console.new.first_title'), t('console.new.first_body', { hours: form.initialHours }), { role: 'note', class: 'cs-banner cs-banner--neutral cs-span-2' }),
            h('div', { class: 'cs-span-2' }, general),
            h('div', { class: 'cs-bar cs-span-2' }, h('div', { class: 'cs-bar__end' },
                h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', href: page('/console/accounts') }, t('console.common.cancel')),
                submit)));

        const value = () => {
            const data = new FormData(node);
            return {
                loginId: String(data.get('loginId') || '').trim(),
                name: String(data.get('name') || '').trim(),
                role: String(data.get('role') || ''),
                opsRoles: data.getAll('opsRoles').map(String),
                dept: String(data.get('dept') || '') || null,
                clinicalRank: data.get('role') === 'clinician' ? String(data.get('clinicalRank') || '') || null : null,
                validUntil: String(data.get('validUntil') || '') || null,
            };
        };

        const sync = () => {
            const v = value();
            const service = v.role !== 'ops';
            const opsAllowed = !service || form.dualRoleConsole;
            opsBoxes.forEach((label) => {
                const box = label.querySelector('input');
                box.disabled = !opsAllowed;
                if (!opsAllowed) box.checked = false;
            });
            // 겸임을 쓰지 않는 병원이면 의료진 서비스 역할에 운영 역할 칸을 보이지 않는다(와이어 화면 A)
            opsField.hidden = !opsAllowed;
            position.disabled = v.role !== 'clinician';
            const filled = v.loginId && v.name && v.role && v.validUntil
                && (service || v.opsRoles.length)
                && (!['clinician', 'support'].includes(v.role) || v.dept)
                && (v.role !== 'clinician' || v.clinicalRank);
            submit.disabled = !filled;
        };

        const loginInvalid = (key) => {
            loginError.textContent = t(key);
            loginError.hidden = false;
            login.setAttribute('aria-invalid', 'true');
            login.focus();
        };

        node.addEventListener('input', sync);
        node.addEventListener('change', sync);
        login.addEventListener('input', () => { loginError.hidden = true; login.removeAttribute('aria-invalid'); });
        node.addEventListener('submit', async (event) => {
            event.preventDefault();
            const v = value();
            general.hidden = true;
            if (!LOGIN.test(v.loginId)) return loginInvalid('console.new.login_format');
            submit.disabled = true;
            try {
                const created = await api('POST', '/users', { ...v, requestId: requestKey });
                showSecret(created);
            } catch (error) {
                if (error.status === 401) return;
                if (error.code === 'LOGIN_ID_EXISTS') loginInvalid('console.new.login_exists');
                else if (error.code === 'LOGIN_ID_FORMAT') loginInvalid('console.new.login_format');
                else {
                    general.textContent = t(error.code === 'DUAL_ROLE_DISABLED' ? 'console.new.dual_off'
                        : error.code === 'REQUEST_REPLAYED' ? 'console.new.replayed' : 'console.state.error');
                    general.hidden = false;
                }
                submit.disabled = false;
            }
        });

        ready(root, banner('neutral', t('console.new.banner_title'), t('console.new.banner_body')), node);
        sync();
    }

    function showSecret(created) {
        const done = () => {
            flash(t('console.accounts.created', { name: created.name }));
            location.assign(page('/console/accounts'));
        };
        const extra = [];
        if (created.folder) {
            // 자동 인입 병원의 의료진 계정: 계정과 함께 만든 스캔 폴더(03.09a)
            extra.push(h('p', { class: created.folder.status === 'CREATED' ? 'cs-help' : 'cs-warn', id: 'console-folder-result' },
                created.folder.status === 'CREATED'
                    ? t('console.new.folder_ok', { path: created.folder.path })
                    : t('console.new.folder_fail'),
                // 만들지 못했을 때만 폴더 상태(03.09a)로 이어 준다
                created.folder.status === 'CREATED' ? null : [' ', textLink(t('console.new.folder_link'), page('/console/folders'))]));
        }
        const actions = [];
        if (created.needsSupervisor) {
            extra.push(h('p', { class: 'cs-warn' }, t('console.new.supervisor_needed')));
            actions.push({
                label: t('console.new.assign'), variant: 'secondary', name: 'assign',
                onclick: () => {
                    flash(t('console.accounts.created', { name: created.name }));
                    location.assign(page(`/console/accounts/${encodeURIComponent(created.userRef)}`));
                },
            });
        }
        actions.push({ label: t('console.common.confirm'), variant: 'primary', name: 'secret-done', onclick: done });
        showTempPassword({
            title: t('console.temp.created_title'),
            name: created.name, loginId: created.loginId,
            secret: created.tempSecret, expiresAt: created.tempSecretExpiresAt, hours: form.initialHours,
            extra, actions,
        });
        created.tempSecret = null;
    }

    load();
}
