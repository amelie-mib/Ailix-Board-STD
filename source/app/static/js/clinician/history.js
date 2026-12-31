/**
 * 07.04 결과, 수정, 승인 이력. 주소 /mediup/cases/{ref}/history(고유 주소, 뒤로 가기 기록에 남음).
 * 들어오는 곳: 06.07 ⑨ [이력 보기], 07.02 [이력 보기].
 *
 * 서버: GET /api/v1/clinician/cases/{ref}/history(API-CLN-HISTORY, 시간 역순, 본문 없음).
 * 줄을 누르면 고른다. ⑦ [선택한 버전 보기]는 읽기 전용(04.01 또는 06.07), ⑧ [이전 버전과 비교]는
 * 07.03, ⑨ 열린 초안이 있으면 [현재 초안 열기] → 06.03, 없으면 [승인본 열기] → 06.07.
 */

import { t, withLang } from '../i18n.js';
import { api } from './http.js';
import { confirmPatientFirst, handleAuthFailure } from './session.js';
import { stateView } from './states.js';
import { actionBar, button, h, metaText, notice, openDialog, selectableRow, selectRow, statusBadge } from './ui.js';
import { API, casePath, crumbs, named, outlineEntries, patientBar, sidebar, stamp } from './case-frame.js';

const view = { ref: '', data: null, picked: null };

// ③ 내용 열. 서버의 content 값 → 문구
const CONTENT = {
    open: 'clinician.history.content.open',
    deleted: 'clinician.history.content.deleted',
    record: 'clinician.history.content.record',
};

// ⑧ 수정 사유 코드 → 06.03a 빠른 사유 문구
const REASON = {
    SOURCE_CORRECTION: 'clinician.review.reason.source',
    UNIT_CLEANUP: 'clinician.review.reason.unit',
    TYPO: 'clinician.review.reason.typo',
    NAME_CLEANUP: 'clinician.review.reason.name',
    OTHER: 'clinician.review.reason.other',
};

export function mount(panel) {
    const page = JSON.parse(document.getElementById('cl-page')?.textContent || '{}');
    view.ref = page.caseRef;
    view.main = h('div', { class: 'cl-summary__main cl-history' });
    panel.replaceChildren(h('div', { class: 'cl-summary' }, view.main));
    if (!view.ref) { location.replace(withLang('/mediup/unavailable')); return; }
    load(true);
}

async function load(enter) {
    stateView(view.main, { kind: 'loading', title: t('clinician.history.loading') });
    const result = await api(`${API}/${encodeURIComponent(view.ref)}/history${enter ? '?enter=true' : ''}`);
    if (handleAuthFailure(result)) return;
    if (!result.ok) {
        if (result.status === 404 || result.status === 410) {
            const next = new URL('/mediup/unavailable', location.href);
            if (result.error?.ref) next.searchParams.set('ref', result.error.ref);
            location.replace(withLang(next.pathname + next.search));
            return;
        }
        if (confirmPatientFirst(result, view.ref)) return;
        if (result.status === 403) { stateView(view.main, { kind: 'forbidden', title: t('clinician.history.forbidden') }); return; }
        // 화면 C: 조회 실패 배너 + 같은 줄 [다시 시도]
        view.main.removeAttribute('aria-busy');
        view.main.classList.add('cl-history--failed');
        view.main.replaceChildren(h('div', { class: 'cl-summary__scroll' }, h('div', { class: 'cl-summary__text' },
            intro(),
            notice({
                tone: 'error', urgent: true, inline: true, children: t('clinician.history.load_failed'),
                actions: [button({ variant: 'secondary', size: 'sm', label: t('clinician.action.retry'), onClick: () => load(false) })],
            }))));
        return;
    }
    view.main.classList.remove('cl-history--failed');
    view.data = result.data;
    view.picked = view.data.items.length ? 0 : null;
    draw();
}

function intro() {
    return h('div', { class: 'cl-out__intro' },
        h('h1', { class: 'cl-review__h1' }, t('clinician.history.title')),
        h('p', { class: 'cl-out__lead' }, t('clinician.history.lead')));
}

/** 버전 칸 · 작업 칸. 본문은 없고 번호와 범위만 */
function labels(row) {
    const n = row.seq;
    switch (row.kind) {
    case 'ai':
        return [t('clinician.history.version.ai', { n: row.revisionNo }),
            t(row.trigger === 'initial' ? 'clinician.history.action.ai_first' : 'clinician.history.action.ai_again', { n: row.documents ?? 0 })];
    case 'open': return [t('clinician.history.version.draft', { n: row.draftNo }), t('clinician.history.action.open')];
    case 'save': return [t('clinician.history.version.draft_save', { n: row.draftNo }), t('clinician.history.action.save')];
    case 'abandon': return [t('clinician.history.version.draft', { n: row.draftNo }), t('clinician.history.action.abandon')];
    case 'approve': return [t('clinician.history.version.approval', { n }),
        t('clinician.history.action.approve', { d: row.draftNo ?? '-', n: row.documents ?? 0 })];
    case 'retract': return [t('clinician.history.version.approval', { n }), t('clinician.history.action.retract')];
    case 'copied': return [t('clinician.history.version.approval', { n }), t('clinician.history.action.copied', { n })];
    case 'printed': return [t('clinician.history.version.approval', { n }), t('clinician.history.action.printed', { n })];
    case 'export_created': return [t('clinician.history.version.approval', { n }), t('clinician.history.action.export_created', { n })];
    case 'downloaded': return [t('clinician.history.version.approval', { n }), t('clinician.history.action.downloaded', { n })];
    default: return [t('clinician.history.version.other'), t('clinician.history.action.other')];
    }
}

/**
 * ⑦ 이 줄로 여는 읽기 전용 보기. 없으면 null(버튼 비활성).
 * 지난 저장 시점은 그 저장의 고친 내용(AI 원래 값 · 고친 값 · 수정 사유)을 작은 창으로 연다.
 * 지난 검토 초안은 그 초안을 고정한 승인본(06.07)으로 연다. 승인되지 않고 닫힌 초안은 열 곳이 없다.
 */
function target(row) {
    if (!row?.available) return null;
    if (row.kind === 'approve') return casePath(view.ref, `/approvals?seq=${row.seq}`);
    if (row.kind === 'ai') return casePath(view.ref, `/summary?revision=${row.revisionNo}`);
    // 승인 없이 닫은 초안: 과거 저장 시점과 같은 편집 내용 창(읽기 전용)
    if (row.closed && (row.kind === 'open' || row.kind === 'abandon')) return () => changesDialog(row);
    if (row.kind !== 'open' && row.kind !== 'save') return null;
    if (view.data.openDraft && row.draftNo === latestDraft()) {
        return row.kind === 'save' ? () => changesDialog(row) : casePath(view.ref, '/review');
    }
    if (row.kind === 'save') return () => changesDialog(row);
    const fixed = view.data.items.find((r) => r.kind === 'approve' && r.draftNo === row.draftNo && r.available);
    return fixed ? casePath(view.ref, `/approvals?seq=${fixed.seq}`) : null;
}

function go(open) {
    if (typeof open === 'function') open();
    else location.assign(open);
}

/** ⑦ · ⑧ 저장 시점 읽기 전용: 절, AI 원래 값, 고친 값, 수정 사유(12-15 PO) */
function changesDialog(row) {
    const changes = row.changes || [];
    const reason = (c) => [c.reasonCode && REASON[c.reasonCode] ? t(REASON[c.reasonCode]) : null, c.note].filter(Boolean).join(' · ');
    const body = changes.length
        ? h('table', { class: 'cl-review__table cl-history__changes' },
            h('thead', {}, h('tr', {},
                h('th', { scope: 'col' }, t('clinician.history.changes.section')),
                h('th', { scope: 'col' }, t('clinician.history.changes.before')),
                h('th', { scope: 'col' }, t('clinician.history.changes.after')),
                h('th', { scope: 'col' }, t('clinician.history.changes.reason')))),
            h('tbody', {}, changes.map((c) => h('tr', {},
                h('th', { scope: 'row' }, named(c.section) || '-'),
                h('td', {}, c.before ?? t('clinician.history.changes.added')),
                h('td', {}, c.after ?? t('clinician.history.changes.deleted')),
                h('td', {}, reason(c) || '-')))))
        : h('p', {}, t('clinician.history.changes.none'));
    openDialog({
        title: t('clinician.history.changes.title', { n: row.draftNo, at: stamp(row.at) }),
        body,
        cancel: button({ variant: 'secondary', size: 'sm', label: t('clinician.action.close') }),
    });
}

function basisText({ documents: n, excluded: m }) {
    return m ? t('clinician.basis.documents_excluded', { n, m }) : t('clinician.basis.documents', { n });
}

/** 참조: AI 엔진과 스키마 버전, 자료 묶음. 서버가 준 값만 보인다.
 * 자료 묶음은 06.07 과 같은 '기준 문서 {n}건(제외 {m})'. 묶음 해시는 화면에 쓰지 않는다(12-16 11:50 PO) */
function reference(row) {
    if (!row) return null;
    const parts = [
        row.engineVersion ? t('clinician.history.ref.engine', { v: row.engineVersion }) : null,
        row.schemaVersion ? t('clinician.history.ref.schema', { v: row.schemaVersion }) : null,
        row.basis ? t('clinician.history.ref.set', { v: basisText(row.basis) }) : null,
    ].filter(Boolean);
    if (!parts.length) return null;
    return metaText({ as: 'p', children: t('clinician.history.ref.line', { parts: parts.join(' · ') }) });
}

function latestDraft() {
    return Math.max(0, ...view.data.items.filter((r) => r.draftNo).map((r) => r.draftNo));
}

/** ⑧ 비교: 열린 검토 초안보다 새 AI 결과 줄일 때만(AI 결과끼리 · 승인본끼리 비교는 v1.0 제외) */
function comparable(row) {
    // 07.03 은 열린 검토 초안과 그보다 새 AI 결과만 비교한다(서버가 그 번호를 준다)
    return row?.kind === 'ai' && row.available && row.revisionNo === view.data.compareTo;
}

function table() {
    const body = h('tbody');
    view.data.items.forEach((row, index) => {
        const [version, action] = labels(row);
        const tr = selectableRow({
            selected: index === view.picked,
            label: `${version}, ${action}`,
            onSelect: (node) => { view.picked = index; selectRow(body, node); drawBar(); drawRef(); },
            children: [
                h('th', { scope: 'row' }, version),
                h('td', {}, action),
                h('td', {}, row.by || t('clinician.history.system')),
                h('td', { class: 'num' }, stamp(row.at)),
                h('td', {}, statusBadge({ tone: 'neutral', children: t(CONTENT[row.content] || (row.available ? CONTENT.open : CONTENT.record)) })),
            ],
        });
        body.append(tr);
    });
    return h('table', { class: 'cl-review__table cl-history__table' },
        h('thead', {}, h('tr', {},
            h('th', { scope: 'col' }, t('clinician.history.col.version')),
            h('th', { scope: 'col' }, t('clinician.history.col.action')),
            h('th', { scope: 'col' }, t('clinician.history.col.user')),
            h('th', { scope: 'col' }, t('clinician.history.col.at')),
            h('th', { scope: 'col' }, t('clinician.history.col.content')))),
        body);
}

function drawBar() {
    const row = view.picked === null ? null : view.data.items[view.picked];
    const open = target(row);
    const left = [view.data.openDraft
        ? button({ variant: 'secondary', size: 'sm', label: t('clinician.action.open_draft'), onClick: () => location.assign(casePath(view.ref, '/review')) })
        : button({ variant: 'secondary', size: 'sm', label: t('clinician.action.open_approval'), onClick: () => location.assign(casePath(view.ref, '/approvals')) })];
    // ⑧ 재처리로 나온 새 AI 결과 줄을 골랐고 열린 검토 초안이 있을 때만 보인다. 다른 줄에서는 숨김(12-15 PO)
    const right = [
        comparable(row) ? button({
            variant: 'secondary', size: 'sm', label: t('clinician.action.compare_previous'),
            onClick: () => location.assign(casePath(view.ref, '/compare?from=history')),
        }) : null,
        // 볼 수 없는 줄(내용 삭제 · 사건 줄)을 고르면 이유 없는 비활성 대신 버튼을 숨긴다(12-16 11:50 PO)
        row && !open ? null
            : button({ variant: 'primary', size: 'sm', label: t('clinician.action.view_selected'), disabled: !open, onClick: () => go(open) }),
    ].filter(Boolean);
    const bar = actionBar({ label: t('clinician.history.title'), left, right });
    view.bar.replaceWith(bar);
    view.bar = bar;
}

function drawRef() {
    const row = view.picked === null ? null : view.data.items[view.picked];
    view.ref_line.replaceChildren(...[reference(row)].filter(Boolean));
}

function draw() {
    const data = view.data;
    patientBar(data.patient);
    crumbs(data.displayNo, 'clinician.history.crumb');
    sidebar({
        ref: view.ref, current: 'review', toc: outlineEntries(data.outline), documents: data.counts.listed || null, chat: data.settings.chat,
        chatReady: data.counts.done > 0, review: data.review || { draft: null, approval: null },
    });
    view.bar = h('div');
    view.ref_line = h('div', { class: 'cl-history__ref', 'aria-live': 'polite' });
    view.main.removeAttribute('aria-busy');
    view.main.replaceChildren(
        h('div', { class: 'cl-summary__scroll' }, h('div', { class: 'cl-summary__text' },
            intro(),
            data.items.length ? table() : stateHolder(),
            view.ref_line)),
        view.bar);
    drawBar();
    drawRef();
}

function stateHolder() {
    const box = h('div');
    stateView(box, { kind: 'empty', title: t('clinician.history.empty') });
    return box;
}
