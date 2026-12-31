/**
 * ADM 01.02 알림 상세와 조치 이력
 *
 * 원인을 확인하기 전에는 '아직 원인 확인 전'으로 보이고 정상이나 해결로 그리지 않는다
 * (TEST-ADM-AL-01). 담당 지정은 버전을 보내고, 다른 사람이 먼저 바꾸면 409 를 받아 최신
 * 내용을 다시 불러온다. 권한이 없으면 조회만 하고 버튼을 숨긴다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { badge, banner, button, dialog, failed, forbidden, h, loading, ready, textLink, toast } from './ui.js';
import { clock } from './jobs.js';

export const LEVELS = { WARNING: 'console.alert.level_warning', CRITICAL: 'console.alert.level_critical' };
const NAMES = {
    CUTOFF_PROCESSING: 'console.alert.name_cutoff',
    STORAGE_WARN: 'console.alert.name_storage_warn',
    STORAGE_FULL: 'console.alert.name_storage_full',
    PROCESSING_DELAY: 'console.alert.name_delay',
    ENGINE_DOWN: 'console.alert.name_engine_down',
    ENGINE_COPY_LEFT: 'console.alert.name_engine_copy_left',
};
const STATUSES = {
    OPEN: ['console.alert.st_open', 'warning'],
    ACTING: ['console.alert.st_acting', 'info'],
    RESOLVED: ['console.alert.st_resolved', 'success'],
    CLOSED: ['console.alert.st_closed', 'neutral'],
};
const IMPACTS = { DELAY: 'console.alert.impact_delay', READ: 'console.alert.impact_read', QUESTION: 'console.alert.impact_question' };
const EVENTS = {
    RAISED: 'console.alert.ev_raised',
    RECURRED: 'console.alert.ev_recurred',
    ASSIGNED: 'console.alert.ev_assigned',
    NOTE: 'console.alert.ev_note',
    STATUS: 'console.alert.ev_status',
    LINKED: 'console.alert.ev_linked',
};
// 이어진 08.01 장애 기록의 원인 영역
const CAUSE_AREAS = {
    PRODUCT: 'console.incidents.c_product',
    ENGINE: 'console.incidents.c_engine',
    HOSPITAL: 'console.incidents.c_hospital',
    JOINT: 'console.incidents.c_joint',
};

/** ① 배너 원인 요약: 이어진 장애 기록의 원인 영역 · 제목(Q-174). 없으면 null */
export function causeSummary(cause) {
    if (!cause) return null;
    return cause.causeArea && CAUSE_AREAS[cause.causeArea] ? `${t(CAUSE_AREAS[cause.causeArea])} · ${cause.title}` : cause.title;
}

export function alertName(code) {
    return t(NAMES[code] || 'console.alert.name_unknown');
}

function levelText(level) {
    return t(LEVELS[level] || LEVELS.WARNING);
}

function statusBadge(status) {
    const [key, tone] = STATUSES[status] || STATUSES.OPEN;
    return badge(t(key), tone);
}

function resultCell(event) {
    if (event.event === 'RAISED' && event.result === 'PENDING') {
        return [event.count ? t('console.alert.count', { n: event.count }) : null, ' ', badge(t('console.alert.pending'), 'neutral')];
    }
    if (event.event === 'ASSIGNED') return event.assigneeName || '–';
    if (event.event === 'NOTE') return event.note || '–';
    if (event.event === 'STATUS') return t((STATUSES[event.result] || STATUSES.OPEN)[0]);
    if (event.event === 'LINKED') return event.result || '–';
    return event.count ? t('console.alert.count', { n: event.count }) : '–';
}

function tile(key, label, value, note) {
    return h('div', { class: 'cs-tile', dataset: { tile: key } },
        h('p', { class: 'cs-tile__label' }, label),
        h('p', { class: 'cs-tile__value' }, value),
        note ? h('p', { class: 'cs-tile__note' }, note) : null);
}

export function startAlert() {
    const root = document.getElementById('console-screen');
    const ref = decodeURIComponent(location.pathname.split('/').pop() || '');
    let view = null;

    async function load(notice) {
        loading(root);
        try {
            view = await api('GET', `/alerts/${encodeURIComponent(ref)}`);
        } catch (error) {
            if (error.status === 401) return;
            if (error.status === 403) forbidden(root);
            else failed(root, t(error.status === 404 ? 'console.alert.not_found' : 'console.alert.err_load'), error.status === 404 ? null : () => load());
            return;
        }
        draw(notice);
    }

    function openAssign() {
        const select = h('select', { class: 'cs-select', id: 'console-alert-assignee', 'aria-describedby': 'console-alert-assignee-help' },
            h('option', { value: '' }, t('console.alert.choose')),
            view.assignees.map((p) => h('option', { value: p.ref, selected: view.assignee?.ref === p.ref }, `${p.name} | ${p.roles.join(', ')}`)));
        const note = h('textarea', { class: 'cs-input', id: 'console-alert-note', maxlength: 500, rows: 3, 'aria-describedby': 'console-alert-note-help' });
        const error = h('p', { class: 'cs-error', id: 'console-alert-error', role: 'alert', hidden: true });
        let saving = false;
        const { close } = dialog({
            title: t('console.alert.assign'),
            body: [
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: 'console-alert-assignee' }, t('console.alert.assignee')),
                    select,
                    h('p', { class: 'cs-help', id: 'console-alert-assignee-help' }, t('console.alert.assignee_help'))),
                h('div', { class: 'cs-field' },
                    h('label', { class: 'cs-field__label', for: 'console-alert-note' }, t('console.alert.note')),
                    note,
                    h('p', { class: 'cs-help', id: 'console-alert-note-help' }, t('console.alert.note_help'))),
                error,
            ],
            actions: [
                { label: t('console.alert.cancel'), name: 'cancel' },
                {
                    label: t('console.alert.save'), variant: 'primary', name: 'save',
                    onclick: async (done) => {
                        if (saving) return;
                        if (!select.value) {
                            error.hidden = false;
                            error.textContent = t('console.alert.choose_required');
                            select.focus();
                            return;
                        }
                        saving = true;
                        try {
                            view = await api('POST', `/alerts/${encodeURIComponent(ref)}/assign`, {
                                assigneeRef: select.value,
                                note: note.value.trim() || null,
                                expectedVersion: view.version,
                                requestId: requestId(),
                            });
                        } catch (failure) {
                            saving = false;
                            if (failure.status === 401) return;
                            if (failure.status === 409) {
                                done();
                                load(t('console.alert.conflict'));
                                return;
                            }
                            error.hidden = false;
                            error.textContent = t(failure.status === 422 ? 'console.alert.err_assignee' : 'console.alert.err_save');
                            return;
                        }
                        done();
                        draw();
                        toast(t('console.alert.saved'));
                    },
                },
            ],
        });
        return close;
    }

    function draw(notice) {
        const v = view;
        const head = t('console.alert.banner_head', { level: levelText(v.level), name: alertName(v.code) });
        // 원인은 08.01 장애 기록으로 적는다. 잇기 전에는 해결 여부와 관계없이 '원인 확인 전'
        const cause = v.cause ? t('console.alert.banner_cause', { cause: causeSummary(v.cause) }) : t('console.alert.banner_pending');
        const incident = v.cause
            ? textLink(t('console.alert.incident_view', { ref: v.cause.ref }), page('/console/support', { ref: v.cause.ref }))
            : h('a', { class: 'cs-btn cs-btn--secondary cs-btn--md', id: 'console-alert-incident', href: page('/console/support/new', { alertRef: v.ref }) }, t('console.alert.incident_create'));
        const rows = v.events.map((e) => h('tr', { dataset: { event: e.event } },
            h('td', { class: 'cs-nowrap' }, clock(e.at)),
            h('td', {}, t(EVENTS[e.event] || EVENTS.RAISED)),
            h('td', {}, resultCell(e))));
        const impact = v.impact.length ? v.impact.map((code) => t(IMPACTS[code] || IMPACTS.DELAY)).join(', ') : '–';
        const owner = v.assignee
            ? [v.assignee.name || t('console.alert.owner_role')]
            : [t('console.alert.owner_role'), badge(t('console.alert.unassigned'), 'neutral')];
        ready(root,
            notice ? banner('info', notice, null, { id: 'console-alert-notice' }) : null,
            v.collection && !v.collection.ok
                ? banner('neutral', t('console.alert.collect_failed', { time: v.collection.lastAt ? clock(v.collection.lastAt) : '–' }), null, { id: 'console-alert-collection' })
                : null,
            banner(v.level === 'CRITICAL' ? 'error' : 'warning', head, cause, { id: 'console-alert-banner', dataset: { cause: v.cause ? 'CONFIRMED' : 'PENDING' } }),
            h('div', { class: 'cs-tiles cs-tiles--3', id: 'console-alert-tiles' },
                tile('alert', t('console.alert.tile_alert'), [v.ref, statusBadge(v.status)]),
                tile('impact', t('console.alert.tile_impact'), impact),
                tile('owner', t('console.alert.tile_owner'), owner)),
            h('section', { 'aria-labelledby': 'console-alert-events-title' },
                h('h2', { class: 'cs-section-title', id: 'console-alert-events-title' }, t('console.alert.events')),
                h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table cs-table--rows', id: 'console-alert-events', 'aria-labelledby': 'console-alert-events-title' },
                    h('thead', {}, h('tr', {},
                        h('th', { scope: 'col' }, t('console.alert.col_at')),
                        h('th', { scope: 'col' }, t('console.alert.col_event')),
                        h('th', { scope: 'col' }, t('console.alert.col_result')))),
                    h('tbody', {}, rows.length ? rows : h('tr', {}, h('td', { colspan: 3 }, t('console.alert.no_events'))))))),
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                textLink(t('console.alert.jobs_link'), page(v.jobsHref)),
                incident,
                v.canAssign ? button(t('console.alert.assign'), 'primary', 'md', { dataset: { action: 'assign' }, onclick: openAssign }) : null)));
    }

    load();
}
