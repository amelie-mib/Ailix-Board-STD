/**
 * ADM 08.03 내부 공지와 유지보수 안내
 *
 * 예정 점검과 진행 중 장애를 의료진 목록 위(03.01 · 03.02b)와 로그인 화면(02.01)에 알린다.
 * 공지는 서비스를 막지 않는다. 시각은 병원 시간으로 넣고 보인다.
 * 저장 · 게시 · 게시 종료는 추가 권한 '공지 게시'가 있어야 하고 서버가 다시 막는다.
 * 05.02 ⑩ [의료진 안내 작성]에서 오면(?from=health&component=) 기능별 영향을 채운다.
 */

import { t } from '../i18n.js';
import { api, page, requestId } from './http.js';
import { badge, banner, button, dialog, failed, forbidden, formatTime, h, loading, ready, textLink, toast } from './ui.js';
import { tiles } from './policy-ui.js';
import { clock } from './jobs.js';

const TYPES = {
    MAINTENANCE: 'console.notices.type_maintenance',
    INCIDENT: 'console.notices.type_incident',
};
// ⑧ 표시 대상 선택지와 대상 타일 값
const TARGETS = [
    ['BOTH', ['LIST_TOP', 'LOGIN'], 'console.notices.target_both', 'console.notices.target_both_value'],
    ['LIST_TOP', ['LIST_TOP'], 'console.notices.target_list', 'console.notices.target_list_value'],
    ['LOGIN', ['LOGIN'], 'console.notices.target_login', 'console.notices.target_login_value'],
];
const STATES = {
    DRAFT: ['console.notices.s_draft', 'neutral'],
    SCHEDULED: ['console.notices.s_scheduled', 'info'],
    ACTIVE: ['console.notices.s_active', 'success'],
    ENDED: ['console.notices.s_ended', 'neutral'],
};
// 05.02 영향 행과 값(⑥ 자동 채움)
const IMPACT_ROWS = {
    ingest: 'console.health.imp_ingest',
    view: 'console.health.imp_view',
    chat: 'console.health.imp_chat',
    login: 'console.health.imp_login',
};
const IMPACT_VALUES = {
    DELAYED: 'console.health.imp_delayed',
    STOPPED: 'console.health.imp_stopped',
    CHECK: 'console.health.imp_check',
    UNAVAILABLE: 'console.health.imp_unavailable',
    AVAILABLE: 'console.health.imp_available',
};
const ERRORS = {
    NOTICE_TIME_INVALID: 'console.notices.err_time',
    NOTICE_INCOMPLETE: 'console.notices.help',
    NOTICE_TARGET_INVALID: 'console.notices.help',
    NOTICE_WINDOW_ENDED: 'console.notices.err_window_ended',
    NOTICE_CHANGED: 'console.notices.err_changed',
    NOTICE_FORBIDDEN: 'console.notices.no_post',
    NOTICE_NOT_FOUND: 'console.notices.err_missing',
};

function targetKey(targets) {
    const set = new Set(targets || []);
    if (set.has('LIST_TOP') && set.has('LOGIN')) return 'BOTH';
    return set.has('LOGIN') ? 'LOGIN' : 'LIST_TOP';
}

function period(start, end) {
    if (!start) return '–';
    return end ? `${clock(start)} ~ ${clock(end)}` : t('console.notices.since', { start: clock(start) });
}

export function startNotices() {
    const root = document.getElementById('console-screen');
    const body = h('div', { id: 'console-notices-body' });
    const params = new URLSearchParams(location.search);
    let list = { items: [], can: { post: false } };
    let current = null;          // 서버가 아는 공지(없으면 새 공지)
    let id = params.get('notice') || null;
    let busy = false;
    root.replaceChildren(body);

    function draw(prefill) {
        const can = list.can.post;
        const draft = current ? current.draft : {
            type: 'MAINTENANCE', title: '', impact: '', startLocal: '', endLocal: '', targets: ['LIST_TOP', 'LOGIN'],
        };
        if (prefill) Object.assign(draft, prefill);
        const state = current ? current.state : 'DRAFT';

        const type = h('select', { class: 'cs-select', id: 'console-notice-type', name: 'type', disabled: !can },
            Object.entries(TYPES).map(([value, key]) => h('option', { value, selected: draft.type === value }, t(key))));
        const title = h('input', {
            class: 'cs-input', id: 'console-notice-title', name: 'title', type: 'text', maxlength: 100, required: true,
            value: draft.title || '', placeholder: t('console.notices.title_placeholder'), disabled: !can,
            'aria-describedby': 'console-notice-title-error',
        });
        const impact = h('input', {
            class: 'cs-input', id: 'console-notice-impact', name: 'impact', type: 'text', maxlength: 600, required: true,
            value: draft.impact || '', placeholder: t('console.notices.impact_placeholder'), disabled: !can,
            'aria-describedby': 'console-notice-impact-error',
        });
        const start = h('input', {
            class: 'cs-input', id: 'console-notice-start', name: 'startAt', type: 'datetime-local',
            value: draft.startLocal || '', disabled: !can, 'aria-label': t('console.notices.start_label'),
        });
        const end = h('input', {
            class: 'cs-input', id: 'console-notice-end', name: 'endAt', type: 'datetime-local',
            value: draft.endLocal || '', disabled: !can, 'aria-label': t('console.notices.end_label'),
        });
        const target = h('select', { class: 'cs-select', id: 'console-notice-targets', name: 'targets', disabled: !can },
            TARGETS.map(([value, , key]) => h('option', { value, selected: targetKey(draft.targets) === value }, t(key))));
        const titleError = h('p', { class: 'cs-error', id: 'console-notice-title-error', hidden: true }, t('console.notices.err_title'));
        const impactError = h('p', { class: 'cs-error', id: 'console-notice-impact-error', hidden: true }, t('console.notices.err_impact'));
        const status = h('div', { id: 'console-notice-status', 'aria-live': 'polite' });
        const tileBox = h('div', { id: 'console-notice-tiles' });

        function values() {
            const chosen = TARGETS.find(([value]) => value === target.value) || TARGETS[0];
            return {
                type: type.value,
                title: title.value.trim(),
                impact: impact.value.trim(),
                startAt: start.value || null,
                endAt: end.value || null,
                targets: chosen[1],
            };
        }

        // ④ 05.03 시간 동기화: 불일치면 경고, 값을 받지 못하면 서버 시각만
        function clockNote() {
            if (list.clock === 'DRIFT' || list.clock === 'SYNC_FAILED') return t('console.notices.tile_time_mismatch');
            if (list.clock === 'OK') return t('console.notices.tile_time_note');
            return list.serverTime ? t('console.notices.tile_time_server', { time: formatTime(list.serverTime) }) : null;
        }

        function drawTiles() {
            const v = values();
            const chosen = TARGETS.find(([value]) => value === target.value) || TARGETS[0];
            tileBox.replaceChildren(tiles([
                { key: 'type', label: t('console.notices.tile_type'), value: t(TYPES[v.type]) },
                {
                    key: 'target', label: t('console.notices.tile_target'), value: t(chosen[3]),
                    note: v.targets.includes('LOGIN') ? t('console.notices.tile_target_note') : null,
                },
                { key: 'time', label: t('console.notices.tile_time'), value: t('console.notices.tile_time_value'), note: clockNote() },
            ]));
        }
        type.addEventListener('change', drawTiles);
        target.addEventListener('change', drawTiles);
        drawTiles();

        function check() {
            const v = values();
            titleError.hidden = Boolean(v.title);
            impactError.hidden = Boolean(v.impact);
            title.setAttribute('aria-invalid', String(!v.title));
            impact.setAttribute('aria-invalid', String(!v.impact));
            if (!v.title || !v.impact) return false;
            if (v.startAt && v.endAt && v.endAt < v.startAt) {
                status.replaceChildren(banner('error', t('console.notices.err_time'), null, { role: 'alert' }));
                return false;
            }
            if (!v.startAt || (v.type === 'MAINTENANCE' && !v.endAt)) {
                status.replaceChildren(banner('error', t('console.notices.help'), null, { role: 'alert' }));
                return false;
            }
            return true;
        }

        function problem(error, fallback) {
            if (error.status === 401) return;
            status.replaceChildren(banner('error', t(ERRORS[error.code] || fallback), null, { role: 'alert' }));
        }

        // 같은 내용이면 서버가 판을 올리지 않는다(다시 보내도 한 건)
        async function save() {
            const v = values();
            if (!id) id = requestId();
            const saved = await api('PUT', `/notices/${encodeURIComponent(id)}`, { revision: current ? current.revision : 0, draft: v });
            current = saved;
            history.replaceState(null, '', page('/console/support/notices', { notice: id }));
            return saved;
        }

        async function publish(options = {}) {
            const done = await api('POST', `/notices/${encodeURIComponent(id)}/publish`, { revision: current.revision, ...options });
            current = done;
            await reload();
            toast(t('console.notices.published'));
        }

        async function tryPublish(options = {}, close) {
            try {
                await publish(options);
                if (close) close();
            } catch (error) {
                if (close) close();
                if (error.code === 'NOTICE_OVERLAP') {
                    confirmAgain('console.notices.overlap_title', 'console.notices.overlap_body', 'console.notices.overlap_go',
                        { ...options, allowOverlap: true });
                    return;
                }
                if (error.code === 'NOTICE_CLOCK_MISMATCH') {
                    confirmAgain('console.notices.clock_title', 'console.notices.clock_body', 'console.notices.clock_go',
                        { ...options, allowClock: true });
                    return;
                }
                if (error.code === 'NOTICE_SUSPECT_PHI') {
                    confirmAgain('console.notices.suspect_title', 'console.notices.suspect_body', 'console.notices.suspect_go',
                        { ...options, allowSuspect: true });
                    return;
                }
                // 게시 실패: 작성 내용은 그대로 둔다(⑩ 예외)
                problem(error, 'console.notices.err_publish');
            }
        }

        function confirmAgain(titleKey, bodyKey, goKey, options) {
            dialog({
                title: t(titleKey),
                body: [h('p', {}, t(bodyKey))],
                actions: [
                    { label: t('console.notices.cancel'), name: 'cancel' },
                    { label: t(goKey), variant: 'primary', name: 'confirm', onclick: (close) => tryPublish(options, close) },
                ],
            });
        }

        function previewCard(kind, v) {
            return h('div', { class: 'cs-card cs-notice-preview', dataset: { preview: kind } },
                kind === 'list' ? badge(t(TYPES[v.type]), v.type === 'INCIDENT' ? 'warning' : 'info', { icon: false }) : null,
                h('p', { class: 'cs-notice-preview__title' }, v.title),
                h('p', { class: 'cs-help' }, period(current.draft.startAt, current.draft.endAt)),
                h('p', {}, v.impact));
        }

        const saveButton = button(t('console.notices.save'), 'secondary', 'md', { id: 'console-notice-save', disabled: !can });
        const previewButton = button(t('console.notices.preview'), 'primary', 'md', { id: 'console-notice-preview', disabled: !can });
        const endButton = button(t('console.notices.end'), 'secondary', 'md', {
            id: 'console-notice-end-button', disabled: !can || !['ACTIVE', 'SCHEDULED'].includes(state),
        });

        saveButton.addEventListener('click', async () => {
            if (busy) return;
            busy = true;
            status.replaceChildren();
            try {
                await save();
                await reload();
                toast(t('console.notices.saved'));
            } catch (error) {
                problem(error, 'console.notices.err_save');
            } finally {
                busy = false;
            }
        });

        previewButton.addEventListener('click', async () => {
            if (busy) return;
            status.replaceChildren();
            if (!check()) return;
            busy = true;
            try {
                await save();
            } catch (error) {
                problem(error, 'console.notices.err_save');
                busy = false;
                return;
            }
            busy = false;
            const v = values();
            const parts = [];
            if (v.targets.includes('LIST_TOP')) parts.push(h('h3', { class: 'cs-field__label' }, t('console.notices.preview_list')), previewCard('list', v));
            if (v.targets.includes('LOGIN')) {
                parts.push(h('h3', { class: 'cs-field__label' }, t('console.notices.preview_login')), previewCard('login', v),
                    banner('warning', t('console.notices.preview_caution'), null, { id: 'console-notice-caution' }));
            }
            dialog({
                title: t('console.notices.preview_title'),
                body: parts,
                actions: [
                    { label: t('console.notices.cancel'), name: 'cancel' },
                    { label: t('console.notices.publish'), variant: 'primary', name: 'publish', onclick: (close) => tryPublish({}, close) },
                ],
            });
        });

        endButton.addEventListener('click', () => {
            dialog({
                title: t('console.notices.end_title'),
                body: [h('p', {}, t('console.notices.end_body'))],
                actions: [
                    { label: t('console.notices.cancel'), name: 'cancel' },
                    {
                        label: t('console.notices.end'), variant: 'primary', name: 'end',
                        onclick: async (close) => {
                            try {
                                current = await api('POST', `/notices/${encodeURIComponent(id)}/end`, { revision: current.revision });
                                close();
                                await reload();
                                toast(t('console.notices.ended'));
                            } catch (error) {
                                close();
                                problem(error, 'console.notices.err_end');
                            }
                        },
                    },
                ],
            });
        });

        const [stateKey, tone] = STATES[state];
        const others = list.items.filter((n) => n.id !== id);
        ready(body,
            banner('info', t('console.notices.banner_title'), t('console.notices.banner'), { id: 'console-notice-banner' }),
            tileBox,
            h('div', { class: 'cs-section-head' },
                h('h2', { class: 'cs-section-title', id: 'console-notice-form-title' }, t('console.notices.section')),
                h('span', { id: 'console-notice-state', dataset: { state } }, state === 'DRAFT' ? null : badge(t(stateKey), tone)),
                current && current.changed ? h('span', { class: 'cs-help' }, t('console.notices.changed_note')) : null),
            can ? null : banner('warning', t('console.notices.no_post'), null, { id: 'console-notice-readonly' }),
            h('div', { class: 'cs-form cs-form--grid', id: 'console-notice-form' },
                h('div', { class: 'cs-field' }, h('label', { class: 'cs-field__label', for: 'console-notice-type' }, t('console.notices.type_label')), type),
                h('div', { class: 'cs-field' }, h('label', { class: 'cs-field__label', for: 'console-notice-title' }, t('console.notices.title_label')), title, titleError),
                h('div', { class: 'cs-field' }, h('label', { class: 'cs-field__label', for: 'console-notice-impact' }, t('console.notices.impact_label')), impact, impactError),
                h('fieldset', { class: 'cs-field', id: 'console-notice-window' },
                    h('legend', {}, t('console.notices.time_label')),
                    h('div', { class: 'cs-joined' }, start, h('span', { 'aria-hidden': 'true' }, '~'), end)),
                h('div', { class: 'cs-card cs-span-2 cs-notice-target' },
                    h('label', { class: 'cs-field__label', for: 'console-notice-targets' }, t('console.notices.target_label')), target)),
            h('p', { class: 'cs-card__line', id: 'console-notice-help' }, t('console.notices.help')),
            status,
            others.length ? h('section', { id: 'console-notice-list', 'aria-labelledby': 'console-notice-list-title' },
                h('h2', { class: 'cs-section-title', id: 'console-notice-list-title' }, t('console.notices.list_title')),
                h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table' },
                    h('thead', {}, h('tr', {},
                        h('th', { scope: 'col' }, t('console.notices.col_state')),
                        h('th', { scope: 'col' }, t('console.notices.col_type')),
                        h('th', { scope: 'col' }, t('console.notices.col_title')),
                        h('th', { scope: 'col' }, t('console.notices.col_period')),
                        h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.notices.open'))))),
                    h('tbody', {}, others.map((n) => {
                        const shown = n.published || n.draft;
                        const [k, tn] = STATES[n.state];
                        return h('tr', { dataset: { notice: n.id, state: n.state } },
                            h('td', {}, badge(t(k), tn)),
                            h('td', {}, t(TYPES[shown.type])),
                            h('td', {}, shown.title || '–'),
                            h('td', { class: 'cs-nowrap' }, period(shown.startAt, shown.endAt)),
                            h('td', {}, textLink(t('console.notices.open'), page('/console/support/notices', { notice: n.id }))));
                    })))),
                current ? h('p', {}, textLink(t('console.notices.new'), page('/console/support/notices'))) : null) : null,
            h('div', { class: 'cs-bar', id: 'console-notice-actions' },
                endButton,
                h('div', { class: 'cs-bar__end' }, saveButton, previewButton)));
    }

    async function prefillFromHealth() {
        if (params.get('from') !== 'health' || !params.get('component') || current) return null;
        try {
            const found = await api('GET', `/notices/prefill?component=${encodeURIComponent(params.get('component'))}`);
            const lines = Object.entries(found.impact)
                .filter(([row, value]) => IMPACT_ROWS[row] && IMPACT_VALUES[value])
                .map(([row, value]) => `${t(IMPACT_ROWS[row])} ${t(IMPACT_VALUES[value])}`);
            return { type: 'INCIDENT', impact: lines.join(', ') };
        } catch {
            return { type: 'INCIDENT' };   // 영향을 못 채워도 화면은 연다
        }
    }

    async function reload() {
        list = await api('GET', '/notices');
        if (id) {
            current = list.items.find((n) => n.id === id) || current;
        }
        draw();
    }

    async function load() {
        loading(body);
        try {
            list = await api('GET', '/notices');
            if (id) {
                current = list.items.find((n) => n.id === id) || null;
                if (!current) id = null;
            } else {
                // 따로 고르지 않았으면 게시 중 · 예약 · 작성 중인 공지 하나를 연다. 없으면 새 공지
                current = params.get('from') === 'health' ? null : list.items.find((n) => n.state !== 'ENDED') || null;
                id = current ? current.id : null;
            }
            draw(await prefillFromHealth());
        } catch (error) {
            if (error.status === 401) return;
            if (error.status === 403) { forbidden(body); return; }
            failed(body, t('console.notices.err_load'), load);
        }
    }

    load();
}
