/**
 * 로그인(운영콘솔 주소 직접 로그인), 00.01 접근 제한, 00.02 겸임 계정 진입 확인
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';

export function startLogin() {
    const form = document.getElementById('console-login');
    if (!form) return;
    const error = document.getElementById('console-login-error');
    if (new URLSearchParams(location.search).get('expired') === '1') {
        document.getElementById('console-login-expired').hidden = false;
    }
    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        const body = { loginId: String(data.get('loginId') || '').trim(), password: String(data.get('password') || '') };
        error.hidden = true;
        try {
            const result = await api('POST', '/session', body, { guard: false });
            // 비밀번호 변경이 필요하면 의료진 02.01a 화면 A 주소가 온다(00.03)
            location.assign(result.passwordChangeRequired ? result.next : page(result.next));
        } catch (failure) {
            // 잠김과 임시 비밀번호 기한 지남은 의료진 02.02 와 같은 문구
            if (failure.code === 'TEMP_PASSWORD_EXPIRED') {
                const title = document.createElement('strong');
                title.textContent = t('console.login.temp_expired_title');
                const line = document.createElement('span');
                line.append(title, ' ', t('console.login.temp_expired'));
                error.replaceChildren(line);
            } else {
                error.textContent = failure.code === 'ACCOUNT_LOCKED'
                    ? t('console.login.locked')
                    : failure.status === 0 || failure.status >= 500
                        ? t('console.state.error')
                        : t('console.login.failed');
            }
            error.hidden = false;
        }
    });
}

export function startEnter() {
    const form = document.getElementById('console-enter');
    if (!form) return;
    const result = document.getElementById('console-enter-result');
    const revoked = document.getElementById('console-enter-revoked');
    const input = form.elements.password;
    const submit = form.querySelector('button[type="submit"]');
    const show = (key) => {
        result.textContent = t(key);
        result.hidden = false;
        input.setAttribute('aria-invalid', key === 'console.enter.mismatch' ? 'true' : 'false');
    };
    form.querySelector('[data-action="close-tab"]').addEventListener('click', () => {
        // 이 탭만 닫는다. 스크립트가 닫을 수 없는 탭이면 의료진 화면으로 돌아간다
        window.close();
        setTimeout(() => location.assign(page('/mediup/cases')), 200);
    });
    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (!input.value) return input.focus();
        submit.disabled = true;
        result.hidden = true;
        revoked.hidden = true;
        try {
            const data = await api('POST', '/session/reauth', { password: input.value, requestId: requestId() }, { guard: false });
            location.replace(page(data.next));
            return;
        } catch (failure) {
            input.value = '';
            if (failure.code === 'REAUTH_FAILED') show('console.enter.mismatch');
            else if (failure.code === 'ACCOUNT_LOCKED') show('console.enter.locked');
            else if (failure.code === 'CLINICAL_SESSION_EXPIRED') location.assign(page('/console/login', { expired: '1' }));
            else if (failure.status === 403) {
                show('console.enter.revoked');
                revoked.hidden = false;
            } else show('console.enter.unavailable');
        }
        submit.disabled = false;
        input.focus();
    });
}
