/**
 * 기준 부품 미리보기(개발 확인용, CLINICIAN_UI_PREVIEW). 00.10 6장 부품과 4상태, 상태 사전을 한 화면에.
 * 브라우저 시험(tests/e2e/test_clinician_ui_base.py)이 이 화면으로 키보드 동작을 확인한다.
 * 부품 이름(제목)은 코드 이름이라 번역하지 않는다.
 */

import { t } from '../i18n.js';
import {
    TONES, actionBar, button, filterChipGroup, h, iconButton, metaText, notice, openDialog,
    rowEnd, rowMenu, selectRow, selectableRow, setBusy, setCurrentSource, setExpanded, sourceLink,
    statusBadge, textLink, toolbarButton,
} from './ui.js';
import { stateView } from './states.js';
import { STATUS } from './status.js';

function section(id, title, ...children) {
    return h('section', { class: 'cl-preview__section', id: `preview-${id}`, 'aria-labelledby': `preview-${id}-title` },
        h('h2', { class: 'cl-preview__title', id: `preview-${id}-title` }, title),
        ...children);
}

const row = (...children) => h('div', { class: 'cl-preview__row' }, ...children);

function buttons() {
    const busy = button({ variant: 'primary', label: t('clinician.preview.save') });
    busy.addEventListener('click', () => {
        setBusy(busy, true);
        setTimeout(() => setBusy(busy, false), 1500);
    });
    let open = false;
    const expand = button({ variant: 'secondary', label: t('clinician.preview.expand'), expanded: false });
    expand.addEventListener('click', () => {
        open = !open;
        setExpanded(expand, open, t(open ? 'clinician.preview.collapse' : 'clinician.preview.expand'));
    });
    return section('button', 'Button',
        row(...['xs', 'sm', 'md', 'xl'].map((size) => button({ variant: 'primary', size, label: t('clinician.action.view_summary') }))),
        row(
            button({ variant: 'secondary', label: t('clinician.action.view_summary') }),
            button({ variant: 'danger', label: t('clinician.preview.delete_request') }),
            button({ variant: 'primary', label: t('clinician.action.view_summary'), disabled: true }),
            busy,
            expand,
        ),
        row(toolbarButton({ label: t('clinician.preview.fit_page') })),
    );
}

function links() {
    const pane = h('div', { id: 'source-pane', hidden: true });
    const list = h('div', { class: 'cl-preview__row', id: 'preview-sources' });
    const doc = t('clinician.preview.sample_doc');
    for (const page of [1, 3]) {
        const node = sourceLink({ doc, page, onOpen: () => setCurrentSource(list, node) });
        list.append(node);
    }
    list.append(sourceLink({ doc, page: 5, error: true }));
    return section('links', 'TextLink · SourceLink',
        row(
            textLink({ href: '#preview-links', children: t('clinician.action.view_progress') }),
            textLink({ href: '#preview-links', size: 'xs', children: t('clinician.action.view_reason') }),
            textLink({ onClick: () => {}, children: t('clinician.action.view_searched_documents') }),
        ),
        list,
        pane,
    );
}

function chips() {
    const shown = h('p', { class: 'meta-text', id: 'preview-chip-value', 'aria-live': 'polite' }, 'all');
    return section('chips', 'FilterChipGroup',
        filterChipGroup({
            label: t('clinician.preview.chip_group'),
            value: 'all',
            onChange: (value) => { shown.textContent = value; },
            chips: [
                { value: 'all', count: 12, children: t('clinician.preview.all') },
                { value: 'PROCESSING', count: 3, children: t('clinician.status.processing') },
                { value: 'SUMMARY_READY', count: 9, children: t('clinician.status.summary_ready') },
                { value: 'DELETE_REQUESTED', count: 0, disabled: true, children: t('clinician.status.delete_requested') },
            ],
        }),
        shown,
    );
}

function badges() {
    const table = h('table', {},
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t('clinician.preview.col_code')),
            h('th', { scope: 'col' }, t('clinician.preview.col_label')),
            h('th', { scope: 'col' }, t('clinician.preview.col_tone')),
        )),
        h('tbody', {}, Object.entries(STATUS).map(([code, entry]) => h('tr', {},
            h('td', {}, code),
            h('td', {}, entry.tone && entry.kind === 'badge'
                ? statusBadge({ tone: entry.tone, children: t(entry.label, { n: 40 }) })
                : metaText({ children: t(entry.label, { n: 40 }) })),
            h('td', {}, entry.kind === 'meta' ? 'meta' : (entry.tone || t('clinician.preview.tone_undecided'))),
        ))),
    );
    return section('badges', 'StatusBadge · MetaText',
        row(...TONES.map((tone) => statusBadge({ tone, children: t('clinician.status.not_found') }))),
        row(
            statusBadge({ tone: 'success', progress: 'done', children: t('clinician.status.done') }),
            statusBadge({ tone: 'info', progress: 'running', children: t('clinician.status.summarizing') }),
            statusBadge({ tone: 'neutral', progress: 'waiting', children: t('clinician.status.file_queued') }),
            metaText({ children: '2026-11-26 09:30' }),
        ),
        h('h3', { class: 'cl-preview__title' }, t('clinician.preview.status_table')),
        table,
    );
}

function icons() {
    return section('icons', 'IconButton',
        row(
            iconButton({ label: t('clinician.preview.close'), icon: 'x' }),
            iconButton({ label: t('clinician.preview.send'), icon: 'arrow-up', variant: 'primary', size: 'lg' }),
            iconButton({ label: t('clinician.preview.close'), icon: 'x', disabled: true }),
        ),
    );
}

function rows() {
    const list = h('ul', { class: 'cl-preview__list', id: 'preview-rows', role: 'listbox', 'aria-label': 'SelectableRow' });
    const picked = h('p', { class: 'meta-text', id: 'preview-row-value', 'aria-live': 'polite' });
    [1, 2, 3].forEach((n) => {
        const item = selectableRow({
            tag: 'li',
            selected: n === 1,
            onSelect: (node) => { selectRow(list, node); picked.textContent = String(n); },
            children: [
                h('span', {}, `${t('clinician.preview.sample_doc')} p.${n}`),
                rowEnd(t('clinician.preview.view_source')),
            ],
        });
        item.setAttribute('role', 'option');
        list.append(item);
    });
    return section('rows', 'SelectableRow · rowMenu', list, picked, row(rowMenu({
        label: t('clinician.preview.row_menu'),
        items: [
            { label: t('clinician.action.view_reason'), description: '2026-11-26' },
            { label: t('clinician.action.request_restore') },
            { label: t('clinician.action.cancel_delete_request'), disabled: true },
        ],
    })));
}

function notices() {
    return section('notices', 'Notice',
        ...['info', 'warning', 'error', 'success', 'progress'].map((tone) => notice({
            tone,
            children: t('clinician.preview.notice_text'),
            actions: tone === 'error' ? [button({ variant: 'secondary', size: 'xs', label: t('clinician.preview.retry') })] : [],
        })),
    );
}

function actions() {
    const opener = button({ variant: 'secondary', label: t('clinician.preview.open_dialog') });
    opener.addEventListener('click', () => {
        const cancel = button({ variant: 'secondary', label: t('clinician.preview.cancel') });
        const confirm = button({ variant: 'primary', label: t('clinician.preview.confirm') });
        const { close } = openDialog({ title: t('clinician.preview.dialog_title'), body: t('clinician.preview.notice_text'), cancel, primary: confirm });
        confirm.addEventListener('click', close);
    });
    return section('actions', 'actionBar · dialog',
        actionBar({
            label: t('clinician.preview.actions'),
            left: [button({ variant: 'secondary', label: t('clinician.preview.leave') })],
            right: [button({ variant: 'secondary', label: t('clinician.preview.save') }), button({ variant: 'primary', label: t('clinician.action.review') })],
        }),
        row(opener),
    );
}

function states() {
    const target = h('div', { id: 'preview-state' });
    const retry = () => button({ variant: 'secondary', label: t('clinician.preview.retry') });
    const show = {
        loading: () => stateView(target, { kind: 'loading', title: t('clinician.preview.state_loading') }),
        empty: () => stateView(target, { kind: 'empty', title: t('clinician.preview.state_empty') }),
        error: () => stateView(target, { kind: 'error', title: t('clinician.preview.state_error'), text: t('clinician.error.contact'), errorRef: 'ERR-20261126-0001', actions: [retry()] }),
        offline: () => stateView(target, { kind: 'offline', title: t('clinician.preview.state_offline'), errorRef: 'ERR-20261126-0002', actions: [retry()] }),
        forbidden: () => stateView(target, { kind: 'forbidden', title: t('clinician.preview.state_forbidden') }),
    };
    const picker = filterChipGroup({
        label: t('clinician.preview.states'),
        value: 'loading',
        onChange: (kind) => show[kind](),
        chips: Object.keys(show).map((kind) => ({ value: kind, children: kind })),
    });
    show.loading();
    return section('states', t('clinician.preview.states'), picker, target);
}

function toc() {
    const list = document.getElementById('cl-toc');
    if (!list) return;
    const entries = [
        { n: 1, key: 'clinician.preview.toc_one', current: true },
        { n: 2, key: 'clinician.preview.toc_two' },
        { n: 3, key: 'clinician.preview.toc_three', badge: true },
    ];
    for (const entry of entries) {
        list.append(h('li', {}, h('a', {
            class: 'cl-toc__item',
            href: `#toc-${entry.n}`,
            'aria-current': entry.current ? 'location' : undefined,
        },
        h('span', { class: entry.badge ? 'number-badge number-badge--empty' : 'number-badge', 'aria-hidden': 'true' }, String(entry.n)),
        h('span', { class: 'cl-toc__title' }, t(entry.key),
            entry.badge ? statusBadge({ tone: 'neutral', children: t('clinician.status.not_found') }) : null))));
    }
}

export function mount(panel) {
    toc();
    panel.replaceChildren(h('div', { class: 'cl-preview' },
        h('h1', { class: 'cl-preview__title' }, t('clinician.preview.title')),
        buttons(), links(), chips(), badges(), icons(), rows(), notices(), actions(), states()));
}
