/** 06.01 — 사건일, 문서 작성일, 날짜 미확인을 나누고 원문 위치를 보존한다. */
import { t } from '../i18n.js';
import { h } from './dom.js';
import { docName, typeName } from './labels.js';

export function timelineGroups(events, documents, { from, to, onOpen }) {
    const dateLabels = { event: 'mediup.timeline.event', written: 'mediup.timeline.written', unknown: 'mediup.timeline.unknown' };
    const byId = new Map(documents.map((d) => [d.documentId, d]));
    const groups = new Map();
    const labs = new Map();
    for (const row of events) {
        if (!byId.has(row.documentId)) continue;
        if (row.testName) {
            const values = labs.get(row.testName) || [];
            values.push(row);
            labs.set(row.testName, values);
        }
        if ((from || to) && (!row.date || (from && row.date < from) || (to && row.date > to))) continue;
        const bucket = groups.get(row.date) || [];
        bucket.push(row);
        groups.set(row.date, bucket);
    }

    function card(row) {
        const doc = byId.get(row.documentId);
        const values = labs.get(row.testName) || [];
        const differentUnit = values.some((v) => v.documentId !== row.documentId && (!v.unit || !row.unit || v.unit !== row.unit));
        const note = differentUnit && (!row.date || values[0] !== row);
        const source = [docName(doc), row.page ? t('mediup.fields.page_n', { n: row.page }) : t('mediup.cite.page_unknown')].join(' · ');
        return h('button.mu-doclist__row.mu-doclist__row--open', { type: 'button', on: { click: () => onOpen(row) } },
            h('span.mu-doclist__main', {},
                h('span.mu-doclist__name', {}, row.testName ? [row.testName, row.value, row.unit].filter(Boolean).join(' ') : row.text),
                h('span.mu-doclist__meta', {}, [typeName(row.documentType), t(dateLabels[row.dateKind]), source].join(' · ')),
                row.confidence === 'low' ? h('span.mu-note', { title: t('mediup.timeline.check_hint') }, t('mediup.timeline.check_original')) : null,
                note ? h('span.mu-note', {}, t('mediup.timeline.units')) : null),
            h('span.mu-doclist__go', {}, t('mediup.timeline.original')));
    }

    return Array.from(groups, ([date, rows]) => h('section.mu-doclist__group', {},
        h('h3.mu-doclist__head', {}, date || t('mediup.timeline.unknown')), rows.map(card)));
}
