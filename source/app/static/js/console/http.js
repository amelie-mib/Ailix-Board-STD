/**
 * 운영콘솔 API 호출 (/api/v1/console, docs/api-map.md)
 *
 * 세션은 쿠키(__Host-mediup-console)에 있다. 같은 화면에서 보낸 요청임을 서버가 알도록
 * X-MediUp-Session 머리글을 붙인다. 401 은 로그인 화면, 운영 권한이 사라진 403 은 00.01 로 보낸다.
 */

import { lang } from '../i18n.js';

const BASE = '/api/v1/console';
export const langQuery = document.body.dataset.langQuery || '';

export class ApiError extends Error {
    constructor(status, code, details) {
        super(code);
        this.status = status;
        this.code = code;
        this.details = details || {};
    }
}

export function withLang(path) {
    if (lang !== 'en') return path;
    return path + (path.includes('?') ? '&' : '?') + 'lang=en';
}

export function page(path, params = {}) {
    const query = new URLSearchParams(params);
    if (lang === 'en') query.set('lang', 'en');
    const text = query.toString();
    return text ? `${path}?${text}` : path;
}

export function toLogin(expired = false) {
    location.assign(page('/console/login', expired ? { expired: '1' } : {}));
}

/**
 * `guard: false` 면 401 · 403 을 화면 이동 없이 호출한 쪽에 돌려준다(로그인 · 00.02)
 */
export async function api(method, path, body, { guard = true } = {}) {
    const init = {
        method,
        credentials: 'same-origin',
        cache: 'no-store',
        headers: { 'X-MediUp-Session': '1' },
    };
    if (body !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
    }
    let response;
    try {
        response = await fetch(withLang(BASE + path), init);
    } catch {
        throw new ApiError(0, 'NETWORK');
    }
    let data = null;
    try {
        data = await response.json();
    } catch {
        data = null;
    }
    if (response.ok) return data;
    const error = data?.error || {};
    if (guard && response.status === 401) {
        toLogin(true);
    } else if (guard && response.status === 403 && error.code === 'PASSWORD_CHANGE_REQUIRED' && error.details?.next) {
        // 비밀번호를 바꾸기 전에는 운영콘솔 API 가 막힌다. 의료진 02.01a 화면 A 로(00.03)
        location.assign(error.details.next);
    } else if (guard && response.status === 403 && error.code === 'ADMIN_FORBIDDEN' && error.details?.reason !== 'ROLE_REQUIRED') {
        location.assign(page('/console/denied'));
    }
    throw new ApiError(response.status, error.code || 'UNKNOWN', error.details);
}

export function requestId() {
    return crypto.randomUUID();
}
