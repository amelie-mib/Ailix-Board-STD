/**
 * 의료진 서비스 v2.1.0 요청 공통.
 * 세션 자격은 HttpOnly 쿠키에만 있고, 탭 저장소에는 세션 표지(sessionInstance, 해시 앞 32자)만 둔다.
 * 표지 이름은 v2.0.0 화면(session-http.js)과 같게 두어 묶음 3 전까지 옛 03.01 화면이 같은 세션을 쓴다.
 */

const INSTANCE = 'mu.clinical.instance';
const REAUTH = 'mu.clinical.reauthentication';
const CHANNEL = 'mu.clinician.session';

export const AUTH_API = '/api/v1/clinician/auth';

export function instance() {
    try { return sessionStorage.getItem(INSTANCE) || ''; } catch { return ''; }
}

export function bindInstance(value) {
    try {
        if (value) sessionStorage.setItem(INSTANCE, value);
        localStorage.removeItem(REAUTH);
    } catch { /* 저장소가 막힌 브라우저는 쿠키만으로 동작한다 */ }
}

/** 로그아웃 · 만료 뒤: 표지를 지우고 다른 탭도 다시 로그인하게 한다 */
export function forgetSession() {
    try {
        sessionStorage.removeItem(INSTANCE);
        localStorage.setItem(REAUTH, '1');
    } catch { /* 서버 세션은 이미 끝났다 */ }
}

export function headers(extra = {}) {
    const label = instance();
    return { 'X-MediUp-Session': '1', ...(label ? { 'X-MediUp-Session-Instance': label } : {}), ...extra };
}

/**
 * JSON 요청. 결과는 { ok, status, data, error: { code, message, ref } }.
 * 네트워크 실패도 같은 모양으로 돌려준다(status 0). 자동 재전송은 하지 않는다.
 */
export async function api(path, { method = 'GET', body, timeout = 15000 } = {}) {
    const init = { method, headers: headers(body === undefined ? {} : { 'Content-Type': 'application/json' }), cache: 'no-store', credentials: 'same-origin' };
    if (body !== undefined) init.body = JSON.stringify(body);
    if (typeof AbortSignal !== 'undefined' && AbortSignal.timeout) init.signal = AbortSignal.timeout(timeout);
    let response;
    try {
        response = await fetch(path, init);
    } catch {
        return { ok: false, status: 0, data: null, error: { code: 'NETWORK', message: '', ref: null } };
    }
    let data = null;
    try { data = await response.json(); } catch { data = null; }
    if (response.ok) return { ok: true, status: response.status, data, error: null };
    const error = data && data.error ? data.error : { code: 'HTTP_' + response.status, message: '', ref: null };
    return { ok: false, status: response.status, data, error: { code: error.code, message: error.message || '', ref: error.ref || null, details: error.details || null } };
}

export function requestId() {
    if (crypto.randomUUID) return crypto.randomUUID();
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('');
}

/** 여러 탭이 세션 연장 · 만료 · 로그아웃을 함께 따른다(02.03 탭 동기화, 02.03a 다른 탭 연장) */
let channel;
export function sessionChannel() {
    if (!channel && typeof BroadcastChannel !== 'undefined') channel = new BroadcastChannel(CHANNEL);
    return channel;
}

export function announce(message) {
    sessionChannel()?.postMessage(message);
}

/** 같은 서비스 안의 경로만 돌아갈 곳으로 받는다 */
export function safePath(value) {
    if (typeof value !== 'string' || !value.startsWith('/') || value.startsWith('//') || value.includes('\\')) return '';
    return value;
}

/** 02.03 다시 로그인 뒤 돌아갈 화면. 같은 사용자(userKey)일 때만 쓴다 */
const RESUME = 'cl.resume';
export function rememberResume(path, userKey) {
    try { sessionStorage.setItem(RESUME, JSON.stringify({ path: safePath(path), userKey })); } catch { /* 첫 화면으로 간다 */ }
}
/** 새로고침 · 주소 입력으로 만료를 만나면 계정을 읽기 전이다. 이 탭에서 마지막으로 쓴 사용자를 남겨 둔다 */
export function rememberUser(userKey) { rememberResume('', userKey); }
export function lastUser() {
    try { return JSON.parse(sessionStorage.getItem(RESUME) || 'null')?.userKey || ''; } catch { return ''; }
}
export function takeResume(userKey) {
    try {
        const raw = sessionStorage.getItem(RESUME);
        sessionStorage.removeItem(RESUME);
        const value = raw ? JSON.parse(raw) : null;
        return value && value.userKey === userKey ? safePath(value.path) : '';
    } catch { return ''; }
}

/** 다음 화면에 한 번 보일 알림(로그아웃되었습니다, 비밀번호를 바꿨습니다) */
const FLASH = 'cl.flash';
export function setFlash(key) {
    try { sessionStorage.setItem(FLASH, key); } catch { /* 알림 없이 넘어간다 */ }
}
export function takeFlash() {
    try {
        const key = sessionStorage.getItem(FLASH);
        sessionStorage.removeItem(FLASH);
        return key || '';
    } catch { return ''; }
}
