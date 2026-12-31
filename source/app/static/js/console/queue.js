/**
 * ADM 04.04 처리 대기와 대기열 운영
 *
 * 대기와 지연은 실패와 따로 보인다(TEST-ADM-QUEUE-01). v1.0 은 조회만 한다. 대기열은
 * 07.07 운영 작업(새 접수 제한)이 멈추고 다시 보내며, 이 화면에는 조치 버튼이 없다.
 */

import { t } from '../i18n.js';
import { api, page } from './http.js';
import { badge, banner, failed, forbidden, h, loading, ready, textLink } from './ui.js';
import { tiles } from './policy-ui.js';
import { clock, stageText } from './jobs.js';

const STATES = {
    WAITING: ['console.queue.st_waiting', 'neutral'],
    DELAYED: ['console.queue.st_delayed', 'warning'],
    // 엔진에서 질문 대기를 세지 못함. 0 으로 그리지 않는다
    UNKNOWN: ['console.queue.st_unknown', 'neutral'],
};

function questionLabel(row, checkedAt) {
    if (row.count != null) return t('console.queue.questions_n', { n: row.count });
    // Figma 04.04 ⑦: 엔진에서 받지 못하면 0 대신 '확인 불가'와 마지막 확인 시각
    return [t('console.queue.questions_unknown'), h('span', { class: 'cs-cell-note' }, unknownNote(checkedAt))];
}

function unknownNote(checkedAt) {
    return t('console.queue.question_unknown', { time: checkedAt ? clock(checkedAt) : '-' });
}

function waitedAt(row) {
    if (row.at) return clock(row.at);
    return row.kind === 'QUESTION' && row.status === 'UNKNOWN' ? '-' : '–';
}

function stateBadge(status) {
    const [key, tone] = STATES[status] || STATES.WAITING;
    return badge(t(key), tone);
}

function stage(row) {
    return row.kind === 'QUESTION' ? t('console.queue.stage_question') : stageText(row.stage);
}

export function startQueue() {
    const root = document.getElementById('console-screen');
    let view = null;

    async function load() {
        loading(root);
        try {
            view = await api('GET', '/queue');
        } catch (error) {
            if (error.status === 401) return;
            if (error.status === 403) forbidden(root);
            else failed(root, t('console.queue.err_load'), load);
            return;
        }
        draw();
    }

    function draw() {
        const v = view;
        const notes = [];
        // 07.07 운영 작업 중이면 그 안내, 그 밖의 대기열 중단은 일반 안내
        if (v.maintenance) notes.push(banner('info', t('console.queue.paused_title'), t('console.queue.maintenance_body'), { id: 'console-queue-maintenance' }));
        else if (v.state === 'PAUSED') notes.push(banner('warning', t('console.queue.paused_title'), t('console.queue.paused_body'), { id: 'console-queue-paused' }));
        if (v.state === 'STALE') notes.push(banner('warning', t('console.queue.stale_title'), t('console.queue.stale_body'), { id: 'console-queue-stale' }));
        if (v.delayed) notes.push(banner('warning', t('console.queue.delay_title'), t('console.queue.delay_body'), { id: 'console-queue-delay' }));
        const head = h('thead', {}, h('tr', {},
            ['console.queue.col_job', 'console.queue.col_stage', 'console.queue.col_state', 'console.queue.col_at'].map((key) => h('th', { scope: 'col' }, t(key))),
            h('th', { scope: 'col' }, h('span', { class: 'cs-sr-only' }, t('console.queue.col_link')))));
        const rows = v.items.map((row) => h('tr', { dataset: { job: row.jobRef || row.kind, status: row.status } },
            h('th', { scope: 'row', class: row.jobRef ? 'cs-nowrap' : null }, row.jobRef || questionLabel(row, v.chatCheckedAt)),
            h('td', {}, stage(row)),
            h('td', {}, stateBadge(row.status)),
            h('td', { class: 'cs-nowrap' }, waitedAt(row)),
            h('td', { class: 'cs-table__end' }, row.jobRef ? textLink(t('console.queue.detail'), page('/console/jobs', { q: row.jobRef })) : null)));
        const table = h('div', { class: 'cs-table-wrap' }, h('table', { class: 'cs-table', id: 'console-queue-table', 'aria-labelledby': 'console-queue-table-title' },
            head, h('tbody', {}, rows.length ? rows : h('tr', {}, h('td', { colspan: 5 }, h('p', { class: 'cs-state', id: 'console-queue-empty' }, t('console.queue.empty')))))));
        const count = t('console.queue.count', { n: v.waitingCount });
        const limits = v.delayThreshold;
        const speed = v.throughput;
        ready(root,
            notes,
            tiles([
                { key: 'waiting', label: t('console.queue.tile_waiting'), value: count, note: v.qaEnabled ? (v.questionCount == null ? unknownNote(v.chatCheckedAt) : t('console.queue.question_note', { n: v.questionCount })) : null },
                {
                    key: 'oldest', label: t('console.queue.tile_oldest'),
                    value: v.oldestAt ? t('console.queue.oldest', { time: clock(v.oldestAt) }) : '–',
                    note: t('console.queue.threshold', { summary: Math.round(limits.summarySec / 60), chat: limits.chatSec }),
                },
                speed.collecting
                    ? { key: 'throughput', label: t('console.queue.tile_throughput'), value: t('console.queue.collecting'), note: t('console.queue.collecting_note', { n: speed.minimum }) }
                    : {
                        key: 'throughput', label: t('console.queue.tile_throughput'),
                        value: t('console.queue.per_hour', { n: speed.completedLastHour }),
                        note: t('console.queue.average', { sec: speed.averageSec ?? '–' }),
                    },
            ]),
            h('h2', { class: 'cs-section-title', id: 'console-queue-table-title' }, t('console.queue.list')),
            table,
            h('div', { class: 'cs-bar' }, h('div', { class: 'cs-bar__end' },
                textLink(t('console.queue.health_link'), page('/console/health')),
                textLink(t('console.queue.jobs_link'), page('/console/jobs')))));
    }

    load();
}
