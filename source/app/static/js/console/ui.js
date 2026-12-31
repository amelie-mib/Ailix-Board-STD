/**
 * 운영콘솔 공통 부품: 요소 만들기, 대화상자, 알림, 네 가지 상태(불러오는 중 · 빈 · 오류 · 권한 없음)
 *
 * 공통 UI 규칙은 기획 의료진 00.10. 대화상자는 [취소][주 버튼]을 오른쪽에 두고 배경을 막는다.
 */

import { t } from '../i18n.js';

/** h('button', { class: 'cs-btn', onclick }, 'text') */
export function h(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
        if (value === undefined || value === null || value === false) continue;
        if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
        else if (key === 'class') node.className = value;
        else if (key === 'dataset') Object.assign(node.dataset, value);
        else if (value === true) node.setAttribute(key, '');
        else node.setAttribute(key, String(value));
    }
    for (const child of children.flat(Infinity)) {
        if (child === undefined || child === null || child === false) continue;
        node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
}

/** 선 아이콘(24 격자). 글자와 함께만 쓰고 읽기 프로그램에는 숨긴다. console.html 의 ICONS 와 같은 모양 */
const ICONS = {
    info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',
    warning: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4M12 17h.01"/>',
    alert: '<circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    loader: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>',
    'file-up': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4M12 12v6M15 15l-3-3-3 3"/>',
    'chevron-right': '<path d="m9 18 6-6-6-6"/>',
};

export function icon(name) {
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'cs-icon');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.innerHTML = ICONS[name];
    return svg;
}

export function button(label, variant = 'secondary', size = 'md', attrs = {}) {
    return h('button', { type: 'button', class: `cs-btn cs-btn--${variant} cs-btn--${size}`, ...attrs }, label);
}

/** 00.10 StatusBadge 의 톤 아이콘. clinician/ui.js 의 TONE_ICONS 와 같다 */
const BADGE_ICONS = { neutral: 'info', success: 'check', warning: 'warning', info: 'loader', error: 'alert', 'brand-soft': 'info' };

/**
 * 상태 배지. 뜻은 글자로 전하고 톤 아이콘을 늘 붙인다(00.10).
 * 유형 이름처럼 상태가 아닌 태그만 `{ icon: false }`.
 */
export function badge(label, tone = 'neutral', { icon: mark = true } = {}) {
    return h('span', { class: `cs-badge cs-badge--${tone}` }, mark ? icon(BADGE_ICONS[tone]) : null, label);
}

const BANNER_ICONS = { warning: 'warning', error: 'alert', success: 'check' };

/** 안내 배너: 아이콘과 제목 줄, 그 아래 본문. tone 은 neutral · info · success · warning · error */
export function banner(tone, title, body, attrs = {}) {
    return h('div', { class: `cs-banner cs-banner--${tone}`, role: 'status', ...attrs },
        h('p', { class: 'cs-banner__title' }, icon(BANNER_ICONS[tone] || 'info'), title),
        h('p', { class: 'cs-banner__body' }, body));
}

/** 누르는 줄(00.10): 줄 전체가 하나의 누름 영역이고 Enter · Space 로도 고른다. 줄 안 링크와 버튼은 따로다 */
export function pickRow(selected, onpick) {
    return {
        class: 'cs-row--pick',
        tabindex: 0,
        'aria-selected': String(Boolean(selected)),
        onclick: (event) => { if (!event.target.closest('a, button')) onpick(); },
        onkeydown: (event) => {
            if (event.target !== event.currentTarget || (event.key !== 'Enter' && event.key !== ' ')) return;
            event.preventDefault();
            onpick();
        },
    };
}

/** 링크 글자와 뒤 꺾쇠. `cs-link` 버튼도 같은 내용을 쓴다 */
export function linkLabel(label) {
    return [label, icon('chevron-right')];
}

/** 이 계정이 열 수 있는 주소인가. 링크를 그릴지만 정하고 막는 것은 서버다 */
export function canOpen(href) {
    return !(document.body.dataset.closed || '').split(' ').includes(String(href).split('?')[0]);
}

export function textLink(label, href) {
    if (!canOpen(href)) return null;
    return h('a', { class: 'cs-link', href }, linkLabel(label));
}

/** 불러오는 중: 값이 오기 전에는 0 이나 정상을 그리지 않는다 */
export function loading(target) {
    target.setAttribute('aria-busy', 'true');
    target.replaceChildren(h('p', { class: 'cs-state' }, t('console.state.loading')));
}

export function failed(target, message, retry) {
    target.removeAttribute('aria-busy');
    target.replaceChildren(
        h('div', { class: 'cs-state cs-state--error', role: 'alert' },
            h('p', {}, message),
            retry ? button(t('console.state.retry'), 'secondary', 'sm', { onclick: retry }) : null),
    );
}

export function forbidden(target) {
    target.removeAttribute('aria-busy');
    target.replaceChildren(banner('error', t('console.forbidden.title'), t('console.forbidden.body')));
}

/** 빈 자리(null · undefined · false)를 뺀 자식 목록. DOM append 가 "null" 글자를 그리지 않게 */
export function present(children) {
    return children.flat(Infinity).filter((child) => child !== null && child !== undefined && child !== false);
}

// 숫자 칸은 커서 위치를 읽을 수 없어, 눌러서 왔거나 이미 치기 시작했으면 끝에 두고 Tab 으로 왔으면 전체를 고른다
let caretAtEnd = false;

/** 다시 그려도 같은 칸을 찾을 수 있게 초점이 있는 칸의 표지와 커서 위치를 적어 둔다 */
function focusMark(target) {
    const active = document.activeElement;
    if (!active || active === target || !target.contains(active)) return null;
    let selector = '';
    if (active.id) selector = `#${CSS.escape(active.id)}`;
    else if (active.name) {
        selector = `${active.tagName}[name="${CSS.escape(active.name)}"]`;
        if (/^(radio|checkbox)$/.test(active.type)) selector += `[value="${CSS.escape(active.value)}"]`;
    } else if (active.dataset.action) selector = `[data-action="${CSS.escape(active.dataset.action)}"]`;
    if (!selector) return null;
    const same = [...target.querySelectorAll(selector)];
    let range = null;
    try {
        if (typeof active.selectionStart === 'number') range = [active.selectionStart, active.selectionEnd];
    } catch { /* 커서가 없는 칸 */ }
    return { selector, index: same.indexOf(active), count: same.length, range };
}

function restoreFocus(target, mark) {
    if (!mark) return;
    const same = target.querySelectorAll(mark.selector);
    // 같은 이름의 줄 버튼 수가 달라졌으면 다른 줄에 초점을 줄 수 있어 그만둔다
    const node = same.length === mark.count ? same[mark.index] : null;
    if (!node) return;
    node.focus({ preventScroll: true });
    if (mark.range) {
        try { node.setSelectionRange(...mark.range); } catch { /* 커서가 없는 칸 */ }
    } else if (node.type === 'number') {
        if (caretAtEnd) {
            node.type = 'text';
            node.setSelectionRange(node.value.length, node.value.length);
            node.type = 'number';
        } else node.select();
    }
}

/** 화면을 다시 그린다. 쓰던 칸의 초점과 커서는 새 칸으로 옮긴다 */
export function ready(target, ...children) {
    const mark = focusMark(target);
    target.removeAttribute('aria-busy');
    target.replaceChildren(...present(children));
    restoreFocus(target, mark);
}

/*
 * 입력칸의 change 는 포커스가 빠질 때 난다. 버튼을 눌러 포커스가 빠진 순간 화면을 다시 그리면
 * 손을 뗄 때는 새 버튼이라 click 이 사라진다(저장을 두 번 눌러야 함). 누르는 동안에는
 * 다시 그리기를 손을 뗀 뒤로 미룬다. Tab 으로 옮길 때도 change 가 초점 이동보다 먼저 나므로
 * 초점이 다음 칸에 닿은 뒤에 그린다(그래야 `ready` 가 그 칸의 초점을 되살린다).
 */
let pressing = false;
const afterPress = new Set();

function released() {
    setTimeout(() => {
        pressing = false;
        const queued = [...afterPress];
        afterPress.clear();
        queued.forEach((fn) => fn());
    }, 0);
}

document.addEventListener('pointerdown', () => { pressing = true; caretAtEnd = true; }, true);
document.addEventListener('keydown', () => { caretAtEnd = false; }, true);
// 다시 그리기 전에 친 글자가 전체 선택으로 지워지지 않게 한다
document.addEventListener('input', () => { caretAtEnd = true; }, true);
document.addEventListener('pointerup', released, true);
document.addEventListener('pointercancel', released, true);

export function whenReleased(fn) {
    if (pressing) afterPress.add(fn);
    else setTimeout(fn, 0);
}

let toastTimer = 0;

export function toast(message) {
    const node = document.getElementById('console-toast');
    if (!node) return;
    node.textContent = message;
    node.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { node.hidden = true; }, 6000);
}

/** 다음 화면에서 띄울 완료 알림. 주소에 싣지 않고 이 탭에만 둔다 */
export function flash(message) {
    try { sessionStorage.setItem('console.flash', message); } catch { /* 저장소를 막은 브라우저 */ }
}

export function showFlash() {
    try {
        const message = sessionStorage.getItem('console.flash');
        if (message) {
            sessionStorage.removeItem('console.flash');
            toast(message);
        }
    } catch { /* 저장소를 막은 브라우저 */ }
}

/**
 * 대화상자. body 는 노드 배열, actions 는 [{ label, variant, onclick, disabled, ref }] — 마지막이 주 버튼.
 * 닫으면 앞서 누른 요소로 초점을 돌린다. Esc 는 `dismissible` 일 때만 닫는다.
 */
export function dialog({ title, body = [], actions = [], dismissible = true, label }) {
    const opener = document.activeElement;
    const titleId = `cs-dialog-${Math.random().toString(36).slice(2)}`;
    const box = h('div', { class: 'cs-dialog', role: 'dialog', 'aria-modal': 'true', 'aria-labelledby': titleId, 'aria-label': label });
    const backdrop = h('div', { class: 'cs-dialog-backdrop' }, box);
    const close = () => {
        backdrop.remove();
        document.removeEventListener('keydown', onKey, true);
        if (opener && opener.focus) opener.focus();
    };
    const row = h('div', { class: 'cs-actions' });
    for (const action of actions) {
        const node = button(action.label, action.variant || 'secondary', 'md', {
            onclick: () => action.onclick ? action.onclick(close) : close(),
            dataset: action.name ? { action: action.name } : undefined,
            disabled: action.disabled,
        });
        if (action.ref) action.ref(node);
        row.append(node);
    }
    box.append(h('h2', { id: titleId }, title), ...present(body), row);
    function onKey(event) {
        if (event.key === 'Escape' && dismissible) { event.preventDefault(); close(); }
        if (event.key === 'Tab') {
            const items = [...box.querySelectorAll('button, [href], input, select, textarea')].filter((n) => !n.disabled);
            if (!items.length) return;
            const first = items[0];
            const last = items[items.length - 1];
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    }
    document.addEventListener('keydown', onKey, true);
    document.body.append(backdrop);
    (box.querySelector('input, select, textarea') || row.lastElementChild || box).focus();
    return { close, box };
}

export function formatDate(iso) {
    if (!iso) return '';
    const [, month, day] = iso.slice(0, 10).split('-');
    return `${month}-${day}`;
}

export function formatTime(iso) {
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) return '';
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** 오늘(브라우저 기준)에서 n일 뒤의 YYYY-MM-DD */
export function dayAfter(n) {
    const date = new Date();
    date.setDate(date.getDate() + n);
    const pad = (v) => String(v).padStart(2, '0');
    return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}
