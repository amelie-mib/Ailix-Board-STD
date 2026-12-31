/**
 * 06.01 기록의 시간 순 보기. 04.07 문서 목록 안의 상태라 주소는 그대로이고 결과 자리만 바뀐다.
 * 날짜 묶음(사건일, 없으면 '작성일 기준') → 사건(기록 유형, 내용, 문서와 쪽). 검사 값은 원문 그대로,
 * 단위가 다른 같은 검사는 잇지 않고 안내만(K-40). 날짜를 찾지 못한 문서는 맨 아래 따로 센다.
 * 사건 줄을 누르면 그 사건의 원문(04.08, via=event). 배지는 상태 표시만.
 * 서버: GET /api/v1/clinician/cases/{ref}/timeline(사건 · 날짜 · 문서 번호만).
 */

import { t } from '../i18n.js';
import { typeName } from '../doc-types.js';
import { h, icon, metaText, rowEnd, selectableRow } from './ui.js';

// 사건의 기록 유형(06.01 와이어). 여기 없는 유형은 문서 유형 이름(../doc-types.js)을 쓴다
const KIND_KEYS = {
    referral_letter: 'clinician.timeline.kind.referral',
    discharge_summary: 'clinician.timeline.kind.discharge',
    lab: 'clinician.timeline.kind.lab',
    other: 'clinician.timeline.kind.other',
};

function where(event, labels) {
    const name = labels.get(event.docRef) || '';
    return event.page ? t('clinician.timeline.where', { doc: name, page: event.page }) : name;
}

function valueLine(values) {
    const line = h('div', { class: 'cl-timeline__values' });
    values.forEach((value, i) => {
        if (i) line.append(h('span', { class: 'cl-timeline__sep', 'aria-hidden': 'true' }, icon('divider-vertical')));
        line.append(h('span', { class: 'cl-timeline__value' }, [value.name, value.value, value.unit].filter(Boolean).join(' ')));
    });
    return line;
}

function eventRow(event, { labels, open }) {
    const title = Object.hasOwn(KIND_KEYS, event.kind) ? t(KIND_KEYS[event.kind]) : typeName(event.kind);
    const parts = [h('p', { class: 'cl-timeline__kind' }, title)];
    if (event.values) {
        parts.push(valueLine(event.values));
        if (event.values.some((v) => v.unitNote)) parts.push(metaText({ as: 'p', children: t('clinician.timeline.unit_note') }));
    } else {
        parts.push(h('p', { class: 'cl-timeline__text' }, event.text));
    }
    const source = where(event, labels);
    const written = event.dateKind === 'written' ? t('clinician.timeline.written_basis') : null;
    parts.push(metaText({ as: 'p', children: [source, written].filter(Boolean).join(' | ') }));
    const end = t('clinician.documents.open_source');
    const row = selectableRow({
        tag: 'li', label: `${title} ${source} ${end}`,
        onSelect: () => open(event.docRef, event.page),
        children: [h('div', { class: 'cl-timeline__main' }, parts), rowEnd(end)],
    });
    row.classList.add('cl-timeline__event');
    row.dataset.doc = event.docRef;
    return row;
}

/**
 * results 에 시간 순 기록을 그린다. range 는 기록 기간({from, to}, 비우면 전체).
 * open(docRef, page): 원문 열기, showDocs(docRefs): 문서 목록에서 그 문서만 보기.
 * 그린 사건이 없으면 false(부르는 쪽이 빈 상태를 그린다).
 */
export function drawTimeline(results, data, { labels, range, open, showDocs }) {
    const narrowed = Boolean(range.from || range.to);
    const inRange = (day) => (!range.from || day >= range.from) && (!range.to || day <= range.to);
    const list = h('div', { class: 'cl-timeline', id: 'cl-timeline' });
    let shown = 0;
    for (const group of data.groups) {
        if (!inRange(group.date)) continue;
        const events = h('ul', { class: 'cl-timeline__events' });
        for (const event of group.events) events.append(eventRow(event, { labels, open }));
        shown += group.events.length;
        list.append(h('section', { class: 'cl-timeline__group', dataset: { date: group.date } },
            h('h3', { class: 'cl-timeline__date' }, group.date), events));
    }
    // ⑤ ⑥ 날짜 찾지 못함: 기간을 좁히면 넣지 않는다(04.07 기간 필터와 같은 규칙)
    if (data.undated.length && !narrowed) {
        const count = data.undated.length;
        const go = () => (count === 1 ? open(data.undated[0], null) : showDocs(data.undated));
        const end = t('clinician.documents.open_source');
        const text = t('clinician.timeline.undated_docs', { n: count });
        const row = selectableRow({
            tag: 'li', label: `${text} ${end}`, onSelect: go,
            children: [h('div', { class: 'cl-timeline__main' },
                h('p', { class: 'cl-timeline__kind' }, t(KIND_KEYS.other)),
                h('p', { class: 'cl-timeline__text' }, text)), rowEnd(end)],
        });
        row.classList.add('cl-timeline__event', 'cl-timeline__event--undated');
        list.append(h('section', { class: 'cl-timeline__group', dataset: { date: 'unknown' } },
            h('h3', { class: 'cl-timeline__date' }, t('clinician.timeline.undated')),
            h('ul', { class: 'cl-timeline__events' }, row)));
        shown += 1;
    }
    if (!shown) return false;
    results.replaceChildren(list);
    return true;
}
