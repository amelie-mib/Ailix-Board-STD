/**
 * 계정과 인증 화면: 02.01 로그인(+ 02.02 실패 상태), 02.03 세션 만료, 02.01a 비밀번호 변경 A · B.
 * 비밀번호는 화면, 로그, 브라우저 저장소에 남기지 않는다. 실패하면 비밀번호 칸을 비운다.
 */

import { t, withLang } from '../i18n.js';
import { h, icon, notice, setBusy, textLink, button } from './ui.js';
import { AUTH_API, api, announce, bindInstance, forgetSession, requestId, safePath, setFlash, takeFlash, takeResume } from './http.js';

const config = JSON.parse(document.getElementById('cl-auth')?.textContent || '{}');
const screen = document.body.dataset.screen;
const $ = (id) => document.getElementById(id);
// 비밀번호 규칙 값은 서버 검사(local_credentials)와 같은 원본을 페이지가 넘긴다
const rule = config.passwordRule;

/* ------------------------------------------------------------ 공통 */

function fieldError(input, message) {
    const slot = $(`${input.id}-error`);
    if (message) {
        input.setAttribute('aria-invalid', 'true');
        slot.textContent = message;
        slot.hidden = false;
    } else {
        input.removeAttribute('aria-invalid');
        slot.textContent = '';
        slot.hidden = true;
    }
}

function alertBox(node) {
    const slot = $('cl-auth-alert');
    slot.replaceChildren();
    if (node) slot.append(node);
}

function heading(titleKey, textKey, extraKey) {
    $('cl-auth-title').textContent = t(titleKey);
    $('cl-auth-text').textContent = textKey ? t(textKey) : '';
    $('cl-auth-text').hidden = !textKey;
    const extra = $('cl-auth-extra');
    if (extra) extra.hidden = !extraKey;
    if (extra && extraKey) extra.textContent = t(extraKey);
}

function divider() {
    return h('span', { class: 'cl-auth__divider', 'aria-hidden': 'true' }, icon('divider-vertical', 16));
}

/** 02.01 ⑥ 로그인 도움말 · ⑦ 접근 안내: 같은 자리에서 펼침(유지) */
function helpLinks(first) {
    const help = $('cl-auth-help');
    const links = [];
    const toggle = (key) => (event) => {
        const opened = event.currentTarget.getAttribute('aria-expanded') === 'true';
        for (const link of links) link.setAttribute('aria-expanded', 'false');
        help.replaceChildren();
        if (!opened) {
            event.currentTarget.setAttribute('aria-expanded', 'true');
            help.append(h('p', { class: 'cl-auth__help', id: 'cl-auth-help-text' }, t(key)));
        }
    };
    const helpLink = textLink({ children: t('clinician.action.login_help'), onClick: toggle('clinician.auth.help_text'), controls: 'cl-auth-help', expanded: false });
    links.push(helpLink);
    const row = [helpLink];
    if (first === 'access') {
        const access = textLink({ children: t('clinician.action.access_info'), onClick: toggle('clinician.auth.access_text'), controls: 'cl-auth-help', expanded: false });
        links.push(access);
        row.push(divider(), access);
    }
    return row;
}

function setLinks(nodes) {
    $('cl-auth-links').replaceChildren(...nodes);
    $('cl-auth-help').replaceChildren();
}

function errorRef(error) {
    return error && error.ref ? error.ref : '-';
}

/* ------------------------------------------------------------ 02.01 공지(⑨ 화면 B) */

function when(value) {
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) return '';
    const two = (n) => String(n).padStart(2, '0');
    return `${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}`;
}

/** 공지 기간의 끝. 같은 날이면 시각만 적는다('12-15 18:00 ~ 19:00') */
function endOf(start, end) {
    const from = when(start);
    const to = when(end);
    return from.slice(0, 5) === to.slice(0, 5) ? to.slice(6) : to;
}

/** API-PUB-NOTICE-01(운영콘솔 세션이 만든다). 없거나 실패하면 공지 없이 그대로 연다(로그인을 막지 않음) */
async function loginNotices() {
    const result = await api(config.noticeApi, { timeout: 5000 });
    if (!result.ok || !Array.isArray(result.data)) return;
    const slot = $('cl-auth-notice');
    for (const item of result.data.slice(0, 2)) {
        if (!item || typeof item.title !== 'string') continue;
        const impact = typeof item.impact === 'string' ? item.impact : '';
        const text = item.endAt
            ? t('clinician.auth.notice_range', { start: when(item.startAt), end: endOf(item.startAt, item.endAt), impact })
            : t('clinician.auth.notice_from', { start: when(item.startAt), impact });
        slot.append(notice({ tone: 'warning', heading: item.title, children: text }));
    }
}

/* ------------------------------------------------------------ 02.01 · 02.02 */

/** 이 브라우저의 계정과 질문 기능 사용 여부. 화면 주소는 DB 를 열지 않아 화면이 묻는다 */
async function loadState() {
    const query = config.fromConsole ? '?from=console' : '';
    const result = await api(`${AUTH_API}/state${query}`, { timeout: 8000 });
    const value = result.ok && result.data ? result.data : { chat: false, account: null };
    const chat = document.querySelector('[data-value="chat"]');
    if (chat) chat.hidden = value.chat !== true;
    return value;
}

/** state 를 보고 이 화면에 머물기로 정한 뒤에만 본문을 보인다. 옮겨 갈 화면이면 폼이 한 번 보였다가 사라지지 않는다 */
function reveal() {
    const box = $('cl-auth-box');
    box.removeAttribute('data-pending');
    box.removeAttribute('aria-busy');
    // 가려 둔 동안에는 autofocus 가 듣지 않으므로 보인 뒤 첫 칸에 초점을 준다
    const first = [...box.querySelectorAll('[autofocus]')].find((el) => !el.closest('[hidden]'));
    if (first && (document.activeElement === document.body || !document.activeElement)) first.focus();
}

/** 돌아갈 곳: 같은 서비스 경로만, 비밀번호 변경 화면으로는 돌아가지 않는다 */
function backPath() {
    const value = safePath(new URLSearchParams(location.search).get('back') || '');
    return value.startsWith('/mediup/password') ? '' : value;
}

async function mountLogin() {
    const state = await loadState();
    // 이미 로그인한 브라우저: 02.01a 화면 A 나 역할별 첫 화면으로(02.01, 02.03 다른 탭 로그인)
    if (state.account && state.account.kind === 'clinical') {
        location.replace(safePath(state.account.next) || '/');
        return;
    }
    reveal();
    const form = $('cl-login-form');
    const id = $('cl-login-id');
    const password = $('cl-login-password');
    const submit = $('cl-login-submit');
    const flash = takeFlash();
    if (flash) $('cl-auth-notice').append(notice({ tone: 'info', children: t(flash) }));
    setLinks(helpLinks('access'));
    loginNotices();

    const showForm = () => {
        form.hidden = false;
        heading('clinician.auth.login_title', 'clinician.auth.login_text', null);
        alertBox(null);
        setLinks(helpLinks('access'));
        password.value = '';
        password.placeholder = t('clinician.auth.password_placeholder');
        (id.value ? password : id).focus();
    };

    /** 권한 없음 · 기한 지남 · 서버 오류: 폼 대신 안내(02.02) */
    const replaceForm = (titleKey, lines, actions) => {
        form.hidden = true;
        password.value = '';
        heading(titleKey, null, null);
        alertBox(h('div', { class: 'cl-auth__heading' }, lines.map((line) => h('p', { class: 'cl-auth__text' }, line))));
        setLinks(actions);
        $('cl-auth-title').focus();
    };

    const otherAccount = () => button({
        variant: 'secondary', size: 'md', label: t('clinician.action.other_account'),
        onClick: () => { id.value = ''; showForm(); },
    });

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (submit.getAttribute('aria-busy') === 'true') return;
        fieldError(id, id.value.trim() ? '' : t('clinician.auth.empty_login'));
        fieldError(password, password.value ? '' : t('clinician.auth.empty_password'));
        if (!id.value.trim() || !password.value) {
            (!id.value.trim() ? id : password).focus();
            return;
        }
        setBusy(submit, true);
        submit.disabled = true;
        const result = await api(`${AUTH_API}/login`, { method: 'POST', body: { loginId: id.value.trim(), password: password.value, fromConsole: config.fromConsole === true } });
        password.value = '';
        setBusy(submit, false);
        submit.disabled = false;
        if (result.ok) {
            const data = result.data;
            bindInstance(data.sessionInstance);
            announce({ type: 'login' });
            if (data.passwordChangeRequired) { location.replace(safePath(data.next) || config.passwordFirst); return; }
            // 운영콘솔 00.01 에서 왔으면 하던 의료진 화면이 아니라 서버가 정한 운영콘솔 주소로 간다
            location.replace((config.fromConsole ? '' : takeResume(data.userKey)) || safePath(data.next) || '/');
            return;
        }
        const code = result.error.code;
        if (code === 'LOGIN_INVALID') {
            heading('clinician.auth.invalid_title', null, null);
            password.placeholder = t('clinician.auth.password_again');
            setLinks(helpLinks());
            alertBox(notice({ tone: 'error', urgent: true, children: t('clinician.auth.invalid_text') }));
            password.focus();
            return;
        }
        if (code === 'ACCOUNT_LOCKED') {
            alertBox(notice({ tone: 'warning', urgent: true, children: t('clinician.auth.locked_text') }));
            password.focus();
            return;
        }
        if (code === 'LOGIN_FORBIDDEN') {
            replaceForm('clinician.auth.forbidden_title', [t('clinician.auth.forbidden_text'), t('clinician.auth.forbidden_hint')], [otherAccount()]);
            return;
        }
        if (code === 'TEMP_PASSWORD_EXPIRED') {
            replaceForm('clinician.auth.temp_expired_title', [t('clinician.auth.temp_expired_text')], [otherAccount()]);
            return;
        }
        // 인증 서버 오류(타임아웃, 5xx): 문의번호와 [다시 연결]. 비밀번호는 저장하지 않고 다시 보내지 않는다
        const reconnect = button({ variant: 'secondary', size: 'md', label: t('clinician.action.reconnect'), onClick: showForm });
        replaceForm('clinician.auth.unavailable_title', [
            t('clinician.auth.unavailable_ref', { ref: errorRef(result.error) }),
            t('clinician.auth.unavailable_hint'),
        ], [reconnect]);
    });
}

/* ------------------------------------------------------------ 02.03 */

/**
 * 02.03 자동 로그아웃: 버튼은 [다시 로그인] 하나이고 02.01 로 간다. 보던 자리는 session.js 가 이 탭에
 * 남겨 두어 같은 사용자가 로그인하면 02.01 이 그 자리로 돌려보낸다(다른 사용자면 첫 화면).
 */
async function mountExpired() {
    // 서버 기준으로 끝난 세션이면 SESSION_EXPIRED 를 남기고 지운다. 다른 탭도 본문을 가린다
    forgetSession();
    const ended = api(`${AUTH_API}/session/expired`, { method: 'POST', timeout: 5000 });
    announce({ type: 'expired' });
    const again = $('cl-login-again');
    again.addEventListener('click', async () => {
        if (again.getAttribute('aria-busy') === 'true') return;
        setBusy(again, true);
        // 끝난 세션을 지우기 전에 02.01 을 열면 아직 로그인한 것으로 보고 첫 화면으로 보낸다
        await ended;
        setBusy(again, false);
        location.assign(withLang(config.login));
    });
    await loadState();
    reveal();
}

/* ------------------------------------------------------------ 02.01a */

const KINDS = [/[a-z]/, /[A-Z]/, /\d/, /[^A-Za-z0-9]/];

function sequential(value) {
    let same = 1;
    let up = 1;
    let down = 1;
    for (let i = 1; i < value.length; i += 1) {
        const step = value.charCodeAt(i) - value.charCodeAt(i - 1);
        same = step === 0 ? same + 1 : 1;
        up = step === 1 ? up + 1 : 1;
        down = step === -1 ? down + 1 : 1;
        if (Math.max(same, up, down) >= rule.sequence) return true;
    }
    return false;
}

/** 화면 검사는 안내용이다. 서버가 같은 규칙으로 다시 검사한다(local_credentials.password_problem) */
function checks(value, login) {
    const kinds = KINDS.filter((pattern) => pattern.test(value)).length;
    const folded = value.toLowerCase();
    return [
        ['clinician.auth.check_kinds', (kinds >= 2 && value.length >= rule.minLen2Types) || (kinds >= 3 && value.length >= rule.minLen3Types)],
        ['clinician.auth.check_login', Boolean(value) && !(login && folded.includes(login.toLowerCase()))],
        ['clinician.auth.check_sequence', Boolean(value) && !sequential(folded)],
    ];
}

async function mountPassword() {
    const state = await loadState();
    const account = state.account;
    if (!account) { location.replace(config.login); return; }
    if (screen === 'password-first' && !account.pending) { location.replace(safePath(account.home) || '/'); return; }
    if (screen === 'password-self' && account.pending) { location.replace(safePath(account.next) || config.passwordFirst); return; }
    config.loginHint = account.loginHint;
    config.home = safePath(account.home) || '/';
    config.back = backPath() || config.home;
    $('cl-pw-username').value = account.loginHint || '';
    reveal();
    const first = screen === 'password-first';
    const form = $('cl-password-form');
    const current = $('cl-pw-current');
    const next = $('cl-pw-new');
    const confirm = $('cl-pw-confirm');
    const submit = $('cl-password-submit');
    const list = $('cl-pw-checks');
    const fields = [current, next, confirm];
    const query = config.fromConsole ? '?from=console' : '';

    const leave = async () => {
        // 화면 A: 로그아웃 뒤 02.01(다음 로그인 때 다시 이 화면)
        await api(`${AUTH_API}/session?path=PASSWORD`, { method: 'DELETE' });
        if (config.fromConsole) await api('/api/v1/console/session', { method: 'DELETE' });
        forgetSession();
        announce({ type: 'logout' });
        location.replace(config.login);
    };
    const other = first
        ? textLink({ children: t('clinician.action.other_account'), onClick: leave })
        : textLink({ children: t('clinician.action.cancel_back'), href: safePath(config.back) || config.home });
    // 와이어(2167:11, 2167:57): 아래 링크는 하나뿐
    setLinks([other]);

    const render = () => {
        // 입력하는 동안에는 규칙 안내 자리에 충족 여부를 글로 보인다(02.01a ④)
        $('cl-pw-rule-text').hidden = Boolean(next.value);
        list.hidden = !next.value;
        const items = checks(next.value, config.loginHint || '');
        list.replaceChildren(...items.map(([key, ok]) => h('li', {}, t(ok ? 'clinician.auth.check_ok' : 'clinician.auth.check_no', { rule: t(key, { two: rule.minLen2Types, three: rule.minLen3Types }) }))));
        const ruleOk = items.every(([, ok]) => ok);
        const same = confirm.value === next.value;
        if (confirm.value && !same) fieldError(confirm, t('clinician.auth.mismatch'));
        else fieldError(confirm, '');
        submit.disabled = !(current.value && next.value && confirm.value && ruleOk && same) || submit.getAttribute('aria-busy') === 'true';
    };
    for (const field of fields) field.addEventListener('input', render);
    render();

    if (first) {
        // 화면 A 는 브라우저 뒤로 가기로 벗어날 수 없다
        history.pushState({ stay: true }, '', location.href);
        addEventListener('popstate', () => history.pushState({ stay: true }, '', location.href));
    }

    const clear = () => {
        for (const field of fields) field.value = '';
        render();
    };

    const blocked = (titleKey, lines) => {
        form.hidden = true;
        heading(titleKey, null, null);
        alertBox(h('div', { class: 'cl-auth__heading' }, lines.map((line) => h('p', { class: 'cl-auth__text' }, line))));
        setLinks([textLink({ children: t('clinician.action.other_account'), onClick: leave })]);
        $('cl-auth-title').focus();
    };

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (submit.disabled) return;
        for (const field of fields) fieldError(field, '');
        alertBox(null);
        setBusy(submit, true);
        submit.disabled = true;
        const body = { currentPassword: current.value, newPassword: next.value, requestId: requestId() };
        const result = await api(`${AUTH_API}/password${query}`, { method: 'POST', body });
        clear();
        setBusy(submit, false);
        render();
        if (result.ok) {
            if (result.data.sessionInstance) bindInstance(result.data.sessionInstance);
            announce({ type: 'login' });
            if (first) { location.replace(safePath(result.data.next) || config.home); return; }
            setFlash('clinician.auth.changed');
            location.replace(safePath(config.back) || config.home);
            return;
        }
        const code = result.error.code;
        if (code === 'INVALID_CURRENT') { fieldError(current, t(first ? 'clinician.auth.bad_temp' : 'clinician.auth.bad_current')); current.focus(); return; }
        if (code === 'POLICY_VIOLATION') { fieldError(next, t('clinician.auth.rule_failed')); current.focus(); return; }
        if (code === 'REUSED') { fieldError(next, t(first ? 'clinician.auth.reused_temporary' : 'clinician.auth.reused')); current.focus(); return; }
        if (code === 'TEMP_PASSWORD_EXPIRED') { blocked('clinician.auth.temp_expired_title', [t('clinician.auth.temp_expired_text')]); return; }
        if (code === 'ACCOUNT_LOCKED') { blocked('clinician.auth.login_title', [t('clinician.auth.locked_text')]); return; }
        if (result.status === 401) { forgetSession(); location.replace(config.expired); return; }
        // 서버 오류: 문의번호와 [다시 시도]. 자동 재전송 없음
        const retry = button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: () => { alertBox(null); current.focus(); } });
        alertBox(notice({ tone: 'error', urgent: true, children: t('clinician.auth.change_failed', { ref: errorRef(result.error) }), actions: [retry] }));
    });
}

if (screen === 'login') mountLogin();
else if (screen === 'expired') mountExpired();
else mountPassword();
