/**
 * 의료진 서비스 v2.1.0 기준 부품(00.10).
 *
 * 기준: docs/spec/MA_v2.1.0_UI_기준_00.10.md 3장 · 4장 · 6장. 인터페이스는 6장의
 * StatusBadge · MetaText · Button · TextLink · SourceLink · FilterChipGroup + FilterChip ·
 * IconButton · SelectableRow 와 같은 이름과 속성을 쓴다(React 대신 DOM 요소를 돌려줌).
 * 부품마다 받는 속성을 정해 두고 그 밖의 속성은 TypeError 로 막는다 — 상태 배지에
 * onClick · href · tabIndex 를 넘기면 바로 실패한다(금지 1).
 * 자동 검사: tests/clinician/test_ui_rules.py.
 */

import { t } from '../i18n.js';

export const TONES = Object.freeze(['neutral', 'success', 'warning', 'info', 'error', 'brand-soft']);
const BUTTON_VARIANTS = Object.freeze(['primary', 'secondary', 'danger', 'ghost']);
const BUTTON_SIZES = Object.freeze(['xs', 'sm', 'md', 'xl']);

/* 버튼 이름이 상태 말로 끝나면 안 된다(금지 16): '중'(U+C911), '완료'(U+C644 U+B8CC) */
const STATUS_ENDINGS = Object.freeze(['\uC911', '\uC644\uB8CC']);
/* 값이나 건수만 있는 버튼 이름(금지 2): 숫자, 쉼표, 점, 공백, %, '건'(U+AC74), '쪽'(U+CABD) */
const NUMBER_ONLY = /^[\d,.\s%\uAC74\uCABD]+$/;

/* ------------------------------------------------------------ 바탕 도구 */

/** h('button', { class: 'button', onclick }, '...') */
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

function allow(component, props, names) {
    for (const key of Object.keys(props)) {
        if (!names.includes(key)) throw new TypeError(`${component}: ${key}`);
    }
}

function oneOf(component, key, value, values) {
    if (!values.includes(value)) throw new TypeError(`${component}: ${key}=${value}`);
}

/** 버튼 · 링크 이름 검사. 상태 말(금지 16)과 값만 있는 이름(금지 2)을 막는다 */
export function checkActionLabel(label) {
    const text = String(label ?? '').trim();
    if (!text) throw new TypeError('label');
    if (STATUS_ENDINGS.some((end) => text.endsWith(end))) throw new TypeError(`label: ${text}`);
    if (NUMBER_ONLY.test(text)) throw new TypeError(`label: ${text}`);
    return text;
}

/* ------------------------------------------------------------ 아이콘(Lucide, ISC) */

/** 24 격자 선 아이콘. 출처 Lucide Icons(THIRD-PARTY-NOTICES.md) */
const ICONS = Object.freeze({
    info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4"/><path d="M12 8h.01"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    'triangle-alert': '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    'loader-circle': '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>',
    'circle-alert': '<circle cx="12" cy="12" r="10"/><path d="M12 8v4"/><path d="M12 16h.01"/>',
    folders: '<path d="M20 17a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3.9a2 2 0 0 1-1.69-.9l-.81-1.2a2 2 0 0 0-1.67-.9H8a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2Z"/><path d="M2 8v11a2 2 0 0 0 2 2h14"/>',
    'log-out': '<path d="m16 17 5-5-5-5"/><path d="M21 12H9"/><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>',
    'chevron-down': '<path d="m6 9 6 6 6-6"/>',
    'chevron-right': '<path d="m9 18 6-6-6-6"/>',
    'divider-vertical': '<path d="M12 5v14"/>',
    'arrow-up-right': '<path d="M7 7h10v10"/><path d="M7 17 17 7"/>',
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    ellipsis: '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><circle cx="5" cy="12" r="1"/>',
    pencil: '<path d="M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"/><path d="m15 5 4 4"/>',
    copy: '<rect width="14" height="14" x="8" y="8" rx="2" ry="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
    plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
    'arrow-up': '<path d="m5 12 7-7 7 7"/><path d="M12 19V5"/>',
    upload: '<path d="M12 3v12"/><path d="m17 8-5-5-5 5"/><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>',
    'chevron-left': '<path d="m15 18-6-6 6-6"/>',
    minus: '<path d="M5 12h14"/>',
    send: '<path d="M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z"/><path d="m21.854 2.147-10.94 10.939"/>',
    square: '<rect width="14" height="14" x="5" y="5" rx="2"/>',
    files: '<path d="M20 7h-3a2 2 0 0 1-2-2V2"/><path d="M9 18a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h7l4 4v10a2 2 0 0 1-2 2Z"/><path d="M3 7.6v12.8A1.6 1.6 0 0 0 4.6 22h9.8"/>',
    'message-circle-question': '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22Z"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><path d="M12 17h.01"/>',
    'file-text': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
});

/** 장식 아이콘. 읽기 프로그램에는 숨긴다(aria-hidden) */
export function icon(name, size = 16) {
    if (!(name in ICONS)) throw new TypeError(`icon: ${name}`);
    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', size === 16 ? 'cl-icon' : `cl-icon cl-icon--${size}`);
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    svg.innerHTML = ICONS[name];
    return svg;
}

/* 기준/StatusBadge 의 톤 아이콘(Figma 1979:36085) */
const TONE_ICONS = Object.freeze({
    neutral: 'info',
    success: 'check',
    warning: 'triangle-alert',
    info: 'loader-circle',
    error: 'circle-alert',
    'brand-soft': 'info',
});

/* ------------------------------------------------------------ 상태 */

/**
 * StatusBadge({ tone, icon, children }). <span>, 클릭 처리기 · tabindex · role · title 없음.
 * icon 은 기본 true, 04.02 진행 단계의 대기만 false. progress 는 04.02 진행 단계 전용 아이콘.
 */
export function statusBadge(props) {
    allow('statusBadge', props, ['tone', 'icon', 'children', 'progress']);
    const { tone, icon: showIcon = true, children, progress } = props;
    oneOf('statusBadge', 'tone', tone, TONES);
    if (progress !== undefined) oneOf('statusBadge', 'progress', progress, ['done', 'running', 'waiting']);
    const node = h('span', { class: `status-badge status-badge--${tone}` });
    let name = TONE_ICONS[tone];
    if (progress === 'done') name = 'check';
    if (progress === 'running') name = 'loader-circle';
    if (showIcon && progress !== 'waiting') node.append(icon(name, 12));
    node.append(String(children));
    return node;
}

/** MetaText({ children }). 보조 문구와 값. <span> 또는 <p>, 반응 없음 */
export function metaText(props) {
    allow('metaText', props, ['children', 'as', 'size']);
    const { children, as = 'span', size = 12 } = props;
    oneOf('metaText', 'as', as, ['span', 'p']);
    oneOf('metaText', 'size', size, [12, 14]);
    return h(as, { class: size === 14 ? 'meta-text meta-text--14' : 'meta-text' }, children);
}

/**
 * Notice. 배너 자체는 반응 없음, 안의 Button · TextLink 만 행동.
 * 바로 알려야 하는 오류는 urgent(role="alert"), 그 밖은 role="status".
 * neutral 은 늘 보이는 안내(회색), info 는 처리 중 · 준비됨 같은 상태(하늘색). inline 은 버튼을 같은 줄 오른쪽에 둔다.
 */
export function notice(props) {
    allow('notice', props, ['tone', 'heading', 'children', 'actions', 'urgent', 'inline']);
    const { tone = 'info', heading, children, actions = [], urgent = false, inline = false } = props;
    oneOf('notice', 'tone', tone, ['neutral', 'info', 'warning', 'error', 'success', 'progress']);
    for (const action of actions) {
        if (!action.classList.contains('button') && !action.classList.contains('text-link')) {
            throw new TypeError('notice: actions');
        }
    }
    const iconName = { neutral: 'info', info: 'info', warning: 'triangle-alert', error: 'circle-alert', success: 'check', progress: 'loader-circle' }[tone];
    return h('div', { class: `notice notice--${tone}${inline ? ' notice--inline' : ''}`, role: urgent ? 'alert' : 'status' },
        h('span', { class: 'notice__icon' }, icon(iconName, 14)),
        h('div', { class: 'notice__body' },
            heading ? h('p', { class: 'notice__title' }, heading) : null,
            children ? h('p', { class: 'notice__text' }, children) : null,
            actions.length ? h('div', { class: 'notice__actions' }, actions) : null,
        ),
    );
}

/* ------------------------------------------------------------ 행동 */

function spinner() {
    const node = icon('loader-circle', 12);
    node.classList.add('button__spinner');
    return node;
}

/**
 * Button({ variant, size, disabled, busy, expanded, onClick }). <button type="button">.
 * aria-pressed 는 두지 않는다(금지 11). 펼침 · 패널 열기는 expanded → aria-expanded.
 * ghost 는 원문 도구 막대와 줄 메뉴 항목만 — toolbarButton() 으로만 만든다.
 */
export function button(props) {
    allow('button', props, ['variant', 'size', 'label', 'disabled', 'busy', 'expanded', 'controls', 'icon', 'iconSize', 'onClick', 'type']);
    const { variant, size = 'sm', label, disabled = false, busy = false, expanded, controls, icon: iconName, iconSize = 12, onClick, type = 'button' } = props;
    oneOf('button', 'variant', variant, BUTTON_VARIANTS);
    oneOf('button', 'size', size, BUTTON_SIZES);
    oneOf('button', 'type', type, ['button', 'submit']);
    if (variant === 'ghost' && !button.inToolbar) throw new TypeError('button: ghost');
    const text = checkActionLabel(label);
    const node = h('button', {
        type,
        class: `button button--${variant} button--${size}`,
        disabled,
        'aria-controls': controls,
    });
    if (expanded !== undefined) node.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    if (iconName) node.append(icon(iconName, iconSize));
    node.append(h('span', { class: 'button__label' }, text));
    if (onClick) node.addEventListener('click', onClick);
    if (busy) setBusy(node, true);
    return node;
}
button.inToolbar = false;

/** 처리 중: 이름은 그대로, 글자 앞 회전 아이콘 + aria-busy, 다시 누를 수 없음 */
export function setBusy(node, busy) {
    const existing = node.querySelector('.button__spinner');
    if (busy) {
        node.setAttribute('aria-busy', 'true');
        if (!existing) node.prepend(spinner());
    } else {
        node.removeAttribute('aria-busy');
        existing?.remove();
    }
}

/** 펼침 버튼: aria-expanded 와 이름을 함께 바꾼다([전체 추출 결과 보기] ↔ [전체 추출 결과 접기]) */
export function setExpanded(node, expanded, label) {
    node.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    node.querySelector('.button__label').textContent = checkActionLabel(label);
}

/** 원문 도구 막대([쪽 맞춤])와 줄 메뉴 항목에만 쓰는 Button ghost(xs) */
export function toolbarButton(props) {
    button.inToolbar = true;
    try {
        return button({ ...props, variant: 'ghost', size: 'xs' });
    } finally {
        button.inToolbar = false;
    }
}

/**
 * TextLink({ href, onClick, chevron, size, children }). href 면 <a>, 아니면 <button>(같은 화면의 패널 · 대화상자).
 * 좌우 여백 · 바탕 · 테두리 없음, 브랜드 글자 + › (aria-hidden).
 */
export function textLink(props) {
    allow('textLink', props, ['href', 'onClick', 'chevron', 'size', 'children', 'disabled', 'controls', 'expanded']);
    const { href, onClick, chevron = true, size = 'sm', children, disabled = false, controls, expanded } = props;
    oneOf('textLink', 'size', size, ['sm', 'xs']);
    if (href && onClick) throw new TypeError('textLink: href + onClick');
    const text = checkActionLabel(children);
    const cls = size === 'xs' ? 'text-link text-link--xs' : 'text-link';
    const node = href
        ? h('a', { class: cls, href: disabled ? undefined : href, 'aria-disabled': disabled ? 'true' : undefined })
        : h('button', { type: 'button', class: cls, disabled, 'aria-controls': controls });
    if (!href && expanded !== undefined) node.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    node.append(text);
    if (chevron) node.append(h('span', { class: 'text-link__chevron', 'aria-hidden': 'true' }, icon('chevron-right', size === 'xs' ? 12 : 14)));
    if (onClick) node.addEventListener('click', onClick);
    return node;
}

/**
 * SourceLink({ doc, page, current, error, onOpen }). '문서 p.n ↗'.
 * aria-controls="source-pane", 지금 연 출처 aria-current="true", aria-label '{문서} {n}쪽 원문 열기'.
 */
export function sourceLink(props) {
    allow('sourceLink', props, ['doc', 'page', 'current', 'error', 'onOpen', 'controls']);
    const { doc, page, current = false, error = false, onOpen, controls = 'source-pane' } = props;
    if (!doc || !Number.isInteger(page) || page < 1) throw new TypeError('sourceLink: doc/page');
    const node = h('button', {
        type: 'button',
        class: error ? 'source-link source-link--error' : 'source-link',
        'aria-controls': controls,
        'aria-label': t('clinician.source.open', { doc, page }),
        'aria-current': current ? 'true' : undefined,
    }, `${doc} p.${page}`, icon('arrow-up-right', 12));
    if (onOpen) node.addEventListener('click', () => onOpen({ doc, page }));
    return node;
}

/** 지금 연 출처 표시를 옮긴다. 한 화면에 aria-current 는 하나 */
export function setCurrentSource(root, node) {
    for (const other of root.querySelectorAll('.source-link[aria-current="true"]')) other.removeAttribute('aria-current');
    node?.setAttribute('aria-current', 'true');
}

/**
 * FilterChipGroup({ label, value, onChange }) + FilterChip({ value, count, disabled, children }).
 * 같은 화면의 목록만 거른다(금지 10). onChange 가 주소의 경로를 바꾸면 오류를 던진다.
 * 한 묶음에서 aria-pressed="true" 는 항상 1개.
 */
export function filterChipGroup(props) {
    allow('filterChipGroup', props, ['label', 'value', 'onChange', 'chips']);
    const { label, value, onChange, chips } = props;
    if (!label || !Array.isArray(chips) || !chips.length) throw new TypeError('filterChipGroup');
    if (!chips.some((chip) => chip.value === value)) throw new TypeError('filterChipGroup: value');
    const group = h('div', { class: 'filter-chip-group', role: 'group', 'aria-label': label });
    let current = value;
    const select = (next) => {
        if (next === current) return;
        current = next;
        for (const node of group.querySelectorAll('.filter-chip')) {
            node.setAttribute('aria-pressed', node.dataset.value === current ? 'true' : 'false');
        }
        const path = location.pathname;
        onChange?.(current);
        if (location.pathname !== path) throw new Error('filterChipGroup: onChange changed the path');
    };
    for (const chip of chips) group.append(filterChip(chip, chip.value === value, select));
    return group;
}

function filterChip(props, pressed, select) {
    allow('filterChip', props, ['value', 'count', 'disabled', 'children']);
    const { value, count, disabled = false, children } = props;
    const node = h('button', {
        type: 'button',
        class: 'filter-chip',
        'aria-pressed': pressed ? 'true' : 'false',
        disabled,
        dataset: { value },
    }, h('span', { class: 'filter-chip__label' }, children));
    if (count !== undefined) node.append(h('span', { class: 'filter-chip__count' }, String(count)));
    node.addEventListener('click', () => select(value));
    return node;
}

/**
 * IconButton({ label, icon, variant, size, disabled, onClick }). label 필수 → aria-label, title(금지 13).
 */
export function iconButton(props) {
    allow('iconButton', props, ['label', 'icon', 'variant', 'size', 'disabled', 'onClick', 'controls', 'expanded', 'haspopup']);
    const { label, icon: iconName, variant = 'ghost', size = 'md', disabled = false, onClick, controls, expanded, haspopup } = props;
    if (!label || !String(label).trim()) throw new TypeError('iconButton: label');
    oneOf('iconButton', 'variant', variant, ['ghost', 'primary']);
    oneOf('iconButton', 'size', size, ['md', 'lg']);
    const node = h('button', {
        type: 'button',
        class: `icon-button icon-button--${variant}${size === 'lg' ? ' icon-button--lg' : ''}`,
        'aria-label': label,
        title: label,
        disabled,
        'aria-controls': controls,
        'aria-haspopup': haspopup,
    }, icon(iconName, size === 'lg' ? 16 : 16));
    if (expanded !== undefined) node.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    if (onClick) node.addEventListener('click', onClick);
    return node;
}

/**
 * SelectableRow({ selected, onSelect, children }). <tr> 또는 <li>, tabIndex=0, aria-selected,
 * Enter · Space → onSelect. 줄 안 버튼과 링크는 자기 동작만(stopPropagation).
 */
export function selectableRow(props) {
    allow('selectableRow', props, ['tag', 'selected', 'onSelect', 'children', 'label']);
    const { tag = 'tr', selected = false, onSelect, children = [], label } = props;
    oneOf('selectableRow', 'tag', tag, ['tr', 'li']);
    const row = h(tag, {
        class: 'selectable-row',
        tabindex: '0',
        'aria-selected': selected ? 'true' : 'false',
        'aria-label': label,
    }, children);
    const inner = (event) => event.target.closest('button, a, input, select, textarea, [role="menuitem"]');
    row.addEventListener('click', (event) => {
        const target = inner(event);
        if (target && target !== row && row.contains(target)) return;
        onSelect?.(row);
    });
    row.addEventListener('keydown', (event) => {
        if (event.target !== row) return;
        if (event.key === 'Enter' || event.key === ' ') {
            event.preventDefault();
            onSelect?.(row);
        }
    });
    for (const action of row.querySelectorAll('button, a')) {
        action.addEventListener('click', (event) => event.stopPropagation());
    }
    return row;
}

/** 고른 줄 표시를 옮긴다. 같은 목록에서 aria-selected="true" 는 하나 */
export function selectRow(list, row) {
    for (const other of list.querySelectorAll('.selectable-row[aria-selected="true"]')) other.setAttribute('aria-selected', 'false');
    row?.setAttribute('aria-selected', 'true');
}

/** 누르는 줄의 행 끝 표시('원문 보기 ›'). 줄의 일부라 회색이고 따로 반응하지 않는다 */
export function rowEnd(text) {
    return h('span', { class: 'row-end' }, text, h('span', { 'aria-hidden': 'true' }, ' ›'));
}

/* ------------------------------------------------------------ 묶음 규칙 */

function primaryCount(nodes) {
    return nodes.filter((node) => node.classList?.contains('button--primary')).length;
}

/**
 * 화면 아래 동작 줄(02.05, 03.02a, 03.03, 03.04, 03.05, 04.03). <div role="group">.
 * 왼쪽 묶음: 나가는 버튼과 버리는 동작만, 주 버튼 없음(금지 19).
 * 오른쪽 묶음: 이 화면의 동작, 주 버튼은 오른쪽 끝 1개(금지 6). TextLink 금지(금지 18).
 */
export function actionBar(props) {
    allow('actionBar', props, ['label', 'left', 'right']);
    const { label, left = [], right = [] } = props;
    const all = [...left, ...right];
    if (all.some((node) => !node.classList.contains('button'))) throw new TypeError('actionBar: Button only');
    if (primaryCount(left)) throw new TypeError('actionBar: primary on the left');
    if (primaryCount(right) > 1) throw new TypeError('actionBar: one primary');
    if (primaryCount(right) === 1 && !right.at(-1).classList.contains('button--primary')) {
        throw new TypeError('actionBar: primary at the right end');
    }
    return h('div', { class: 'action-bar', role: 'group', 'aria-label': label },
        h('div', { class: 'action-bar__left' }, left),
        h('div', { class: 'action-bar__right' }, right),
    );
}

/** 한 줄(표 행, 묶음)에 주 버튼이 2개 이상이면 오류(금지 6). 화면 시험에서 쓴다 */
export function assertOnePrimaryPerRow(root) {
    const rows = root.querySelectorAll('tr, li, [role="group"], .action-bar, .dialog__footer, .notice__actions');
    for (const row of rows) {
        const count = row.querySelectorAll(':scope > .button--primary, :scope > * > .button--primary, :scope > td .button--primary').length;
        if (count > 1) throw new Error('more than one primary button in a row');
    }
}

/* ------------------------------------------------------------ 줄 메뉴(⋯) */

/**
 * 줄 메뉴: <button aria-haspopup="menu" aria-expanded> + role="menu" 안의 role="menuitem".
 * 누르기 · Enter · Space 로 열고 Esc 나 메뉴 밖 누르기로 닫음(초점은 ⋯ 로). 위아래 화살표로 이동.
 * 마우스 올림으로 열지 않는다. items: [{ label, description, onSelect, disabled }]
 */
export function rowMenu(props) {
    allow('rowMenu', props, ['label', 'items']);
    const { label, items } = props;
    if (!label) throw new TypeError('rowMenu: label');
    const wrap = h('div', { class: 'row-menu' });
    const trigger = h('button', {
        type: 'button',
        class: 'button button--secondary button--xs',
        'aria-haspopup': 'menu',
        'aria-expanded': 'false',
        'aria-label': label,
        title: label,
    }, icon('ellipsis', 12));
    const list = h('ul', { class: 'row-menu__list', role: 'menu', 'aria-label': label, hidden: true });
    const entries = items.map((item) => {
        allow('rowMenu item', item, ['label', 'description', 'onSelect', 'disabled']);
        button.inToolbar = true;
        let entry;
        try {
            entry = button({ variant: 'ghost', size: 'xs', label: item.label, disabled: item.disabled });
        } finally {
            button.inToolbar = false;
        }
        entry.classList.add('row-menu__item');
        entry.setAttribute('role', 'menuitem');
        entry.setAttribute('tabindex', '-1');
        if (item.description) entry.append(metaText({ children: item.description }));
        entry.addEventListener('click', () => { close(); item.onSelect?.(); });
        list.append(h('li', { role: 'none' }, entry));
        return entry;
    });
    const focusAt = (index) => entries.at(index % entries.length)?.focus();
    function open() {
        list.hidden = false;
        trigger.setAttribute('aria-expanded', 'true');
        focusAt(0);
        document.addEventListener('pointerdown', outside, true);
    }
    function close(restore = true) {
        list.hidden = true;
        trigger.setAttribute('aria-expanded', 'false');
        document.removeEventListener('pointerdown', outside, true);
        if (restore) trigger.focus();
    }
    function outside(event) {
        if (!wrap.contains(event.target)) close(false);
    }
    trigger.addEventListener('click', () => (list.hidden ? open() : close()));
    list.addEventListener('keydown', (event) => {
        const index = entries.indexOf(document.activeElement);
        if (event.key === 'Escape') { event.preventDefault(); close(); }
        if (event.key === 'ArrowDown') { event.preventDefault(); focusAt(index + 1); }
        if (event.key === 'ArrowUp') { event.preventDefault(); focusAt(index - 1 + entries.length); }
        if (event.key === 'Tab') close(false);
    });
    wrap.append(trigger, list);
    return wrap;
}

/** 선택 칸: 브라우저 화살표 대신 16px chevron 을 오른쪽 안에 둔다 */
export function selectBox(select, className) {
    return h('div', { class: className ? `cl-select ${className}` : 'cl-select' }, select, icon('chevron-down'));
}

/* ------------------------------------------------------------ 대화상자 */

/**
 * 대화상자: role="dialog" aria-modal="true". 처음 포커스는 첫 입력칸이나 [취소], Esc 는 [취소].
 * 뒤 화면은 inert, 배경 가림 .dialog-scrim(#18181b 50%). 오른쪽에 [취소][주 버튼], 버리는 동작은 왼쪽.
 * alert: 02.03a 처럼 role="alertdialog". 닫으면 열기 전 초점으로 돌아간다.
 */
/*
 * 브라우저 뒤로 = [취소](06.04a · 06.05 · 07.02). 창을 열 때 기록을 하나 두고, 뒤로 가기가 오면 맨 위 창을 취소한다.
 * 버튼으로 닫으면 그 기록이 남는데, 곧바로 화면을 옮기는 버튼과 엇갈리지 않게 거두지 않고
 * 다음 뒤로 가기가 한 번에 지나가게 한다.
 */
const dialogs = [];
let parked = Boolean(history.state?.dialog);

function markDialog() {
    if (!history.state?.dialog) history.pushState({ ...history.state, dialog: true }, '');
    parked = false;
}

addEventListener('popstate', (event) => {
    if (dialogs.length) {
        event.stopImmediatePropagation();
        dialogs.at(-1)();
        // 처리 중이라 취소할 수 없거나 아래에 다른 창이 있으면 그대로 둔다
        if (dialogs.length) markDialog();
        return;
    }
    if (history.state?.dialog) { parked = true; return; }
    if (!parked) return;
    parked = false;
    event.stopImmediatePropagation();
    history.back();
}, true);

export function openDialog(props) {
    allow('openDialog', props, ['title', 'body', 'cancel', 'primary', 'discard', 'alert', 'initialFocus', 'onCancel', 'escape', 'keepOpen', 'width']);
    const { title, body, cancel, primary, discard, alert = false, initialFocus, onCancel, escape, keepOpen = false, width = 480 } = props;
    oneOf('openDialog', 'width', width, [480, 560, 600, 640]);
    if (!title || !cancel) throw new TypeError('openDialog');
    if (primary && !primary.classList.contains('button--primary') && !primary.classList.contains('button--danger')) {
        throw new TypeError('openDialog: primary');
    }
    const previous = document.activeElement;
    const titleId = `cl-dialog-${Math.random().toString(36).slice(2)}`;
    const footer = h('div', { class: 'dialog__footer' },
        discard ? h('div', { class: 'dialog__footer-left' }, discard) : null,
        h('div', { class: 'dialog__footer-right' }, cancel, primary),
    );
    const dialog = h('div', {
        class: width === 480 ? 'dialog' : `dialog dialog--${width}`,
        role: alert ? 'alertdialog' : 'dialog',
        'aria-modal': 'true',
        'aria-labelledby': titleId,
    }, h('h2', { class: 'dialog__title', id: titleId }, title), h('div', { class: 'dialog__body' }, body), footer);
    const scrim = h('div', { class: 'dialog-scrim' }, dialog);
    const siblings = [...document.body.children].filter((node) => node !== scrim && !node.inert);
    for (const node of siblings) node.inert = true;
    document.body.append(scrim);
    const back = () => (escape || cancel).click();
    dialogs.push(back);
    markDialog();
    const close = () => {
        const at = dialogs.indexOf(back);
        if (at >= 0) dialogs.splice(at, 1);
        if (!dialogs.length) parked = Boolean(history.state?.dialog);
        scrim.remove();
        document.removeEventListener('keydown', onKey);
        for (const node of siblings) node.inert = false;
        if (previous instanceof HTMLElement) previous.focus();
    };
    // keepOpen: [저장 후 로그아웃]처럼 결과를 보고 닫는 버튼(부르는 쪽이 close 를 부른다)
    cancel.addEventListener('click', () => { if (!keepOpen) close(); onCancel?.(); });
    // 처리 중에 버튼이 비활성으로 바뀌면 초점이 body 로 빠진다. 그 뒤에도 Esc 와 Tab 을 받으려고 문서에서 듣는다
    function onKey(event) {
        if (!scrim.isConnected) { document.removeEventListener('keydown', onKey); return; }
        if (event.defaultPrevented || [...document.querySelectorAll('.dialog-scrim')].at(-1) !== scrim) return;
        // Esc 는 [취소]. 02.03a 는 Esc = [로그인 유지](escape)
        if (event.key === 'Escape') { event.preventDefault(); (escape || cancel).click(); }
        if (event.key === 'Tab') {
            const focusable = [...dialog.querySelectorAll('button:not([disabled]), a[href], input:not([disabled]), select, textarea, [tabindex="0"]')];
            const first = focusable[0];
            const last = focusable.at(-1);
            if (!dialog.contains(document.activeElement)) { event.preventDefault(); (event.shiftKey ? last : first)?.focus(); return; }
            if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
            if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
        }
    }
    document.addEventListener('keydown', onKey);
    const firstInput = dialog.querySelector('input, select, textarea');
    (initialFocus || firstInput || cancel).focus();
    return { close, dialog };
}
