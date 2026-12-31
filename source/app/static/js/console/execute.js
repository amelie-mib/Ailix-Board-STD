/**
 * 되돌리기 어려운 실행(정책 적용 · 삭제 실행 · 복구 실행)의 확인 대화상자
 *
 * 사유와 비밀번호를 받아 실행한다. 비밀번호가 틀리면 대화상자를 닫지 않고 그 자리에서 알리고,
 * 값은 보낸 뒤 바로 지운다. 2인 승인을 쓰는 병원의 안내 문구도 여기서 만든다.
 */

import { t } from '../i18n.js';
import { banner, dialog, h } from './ui.js';

const INLINE = {
    PASSWORD_MISMATCH: 'console.execute.err_password',
    ACCOUNT_LOCKED: 'console.execute.err_locked',
};

/**
 * @param {{title: string, body?: unknown[], confirm: string, reason?: string,
 *   reasonLabel?: string, passwordLabel?: string, withReason?: boolean,
 *   send: (value: {reason: string, password: string}) => Promise<void>,
 *   fail: (error: unknown) => unknown}} options
 *   send: 실행 요청. fail: 비밀번호 말고 다른 오류일 때(대화상자를 닫은 뒤)
 */
export function executeDialog({ title, body = [], confirm, reason = '', reasonLabel = null, passwordLabel = null, withReason = true, send, fail }) {
    const reasonInput = h('input', { class: 'cs-input', id: 'console-execute-reason', maxlength: 500, autocomplete: 'off', required: true, value: reason });
    const password = h('input', {
        class: 'cs-input', id: 'console-execute-password', type: 'password', maxlength: 128, autocomplete: 'current-password',
        required: true, 'aria-describedby': 'console-execute-error',
    });
    const error = h('p', { class: 'cs-help cs-help--warn', id: 'console-execute-error', role: 'alert' });
    let go = null;
    let busy = false;
    const sync = () => { if (go) go.disabled = busy || (withReason && !reasonInput.value.trim()) || !password.value; };
    reasonInput.addEventListener('input', sync);
    password.addEventListener('input', () => { error.textContent = ''; password.removeAttribute('aria-invalid'); sync(); });
    const submit = async (done) => {
        if (busy || (withReason && !reasonInput.value.trim()) || !password.value) return;
        busy = true;
        sync();
        const value = { reason: reasonInput.value.trim(), password: password.value };
        password.value = '';
        try {
            await send(value);
            done();
        } catch (failure) {
            const key = INLINE[failure?.code];
            if (!key) {
                done();
                await fail(failure);
                return;
            }
            error.textContent = t(key);
            password.setAttribute('aria-invalid', 'true');
            password.focus();
        } finally {
            busy = false;
            sync();
        }
    };
    const shown = dialog({
        title,
        body: [
            ...body,
            withReason ? h('label', { class: 'cs-field', for: 'console-execute-reason' }, h('span', { class: 'cs-field__label' }, reasonLabel || t('console.execute.reason')), reasonInput) : null,
            h('label', { class: 'cs-field', for: 'console-execute-password' }, h('span', { class: 'cs-field__label' }, passwordLabel || t('console.execute.password')), password,
                h('span', { class: 'cs-help' }, t('console.execute.password_help'))),
            error,
        ],
        actions: [
            { label: t('console.common.cancel'), variant: 'secondary', onclick: (done) => { password.value = ''; done(); } },
            { label: confirm, variant: 'primary', name: 'execute-confirm', disabled: true, ref: (node) => { go = node; }, onclick: submit },
        ],
    });
    password.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); go.click(); }
    });
    sync();
    return shown;
}

/** 승인할 다른 정책관리자가 없을 때 실행 버튼 자리에 두는 안내 */
export function noApprover() {
    return banner('warning', t('console.execute.no_approver'), null, { id: 'console-no-approver' });
}
